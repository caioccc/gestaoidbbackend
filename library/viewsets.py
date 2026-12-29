from datetime import datetime

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import (
    Case, DateField, DateTimeField, Exists, F, IntegerField, OuterRef, Prefetch,
    Q, Value, When, Count,
)
from django.utils import timezone
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsChurchRole
from accounts.viewsets import OptionalPaginationMixin

from .models import Book, BookLoan, LibrarySettings, Shelf, natural_sort_key
from .serializers import (
    BookLoanSerializer,
    BookSerializer,
    PublicBookSerializer,
    ReorderSerializer,
    ShelfSerializer,
    SuggestOrderSerializer,
)
from .services import suggest_order


LIBRARY_ROLES = (
    'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'LIDER',
)


def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None


def _search_books(queryset, search):
    if not search:
        return queryset
    return queryset.filter(
        Q(title__icontains=search)
        | Q(authors__icontains=search)
        | Q(isbn__icontains=search)
        | Q(copy_code__icontains=search)
        | Q(classification__icontains=search)
        | Q(call_number__icontains=search)
    )


class ShelfViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = ShelfSerializer
    permission_classes = [IsChurchRole(*LIBRARY_ROLES)]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return Shelf.objects.none()
        qs = Shelf.objects.filter(church=church).annotate(
            books_count=Count('books'),
        ).order_by('code', 'pk')
        search = (self.request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(code__icontains=search)
                | Q(name__icontains=search)
                | Q(room__icontains=search)
                | Q(bookcase__icontains=search)
                | Q(shelf__icontains=search)
                | Q(notes__icontains=search)
            )
        return qs

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)

    @action(detail=True, methods=['post'], url_path='reorder')
    def reorder(self, request, pk=None):
        shelf = self.get_object()
        serializer = ReorderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ids = serializer.validated_data['ids']
        with transaction.atomic():
            queryset = Book.objects.filter(church=request.user.church, shelf=shelf)
            books = list(queryset.select_for_update())
            if not ids:
                ids = [
                    book.id for book in sorted(
                        books, key=lambda book: (book.shelf_position, book.id),
                    )
                ]
            selected = {book.id: book for book in books}
            if len(ids) != len(selected) or any(
                book_id not in selected for book_id in ids
            ):
                raise ValidationError(
                    {'ids': ['Informe exatamente os livros desta estante.']}
                )
            for position, book_id in enumerate(ids, start=1):
                book = selected[book_id]
                book.shelf_position = position
                book.save(update_fields=['shelf_position', 'updated_at'])
        reordered = Book.objects.filter(
            church=request.user.church, shelf=shelf,
        ).order_by('shelf_position', 'id')
        return Response(
            BookSerializer(
                reordered, many=True, context=self.get_serializer_context(),
            ).data
        )


class BookViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = BookSerializer
    permission_classes = [IsChurchRole(*LIBRARY_ROLES)]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return Book.objects.none()
        params = self.request.query_params
        qs = Book.objects.filter(church=church).select_related('shelf').prefetch_related(
            Prefetch(
                'loans',
                queryset=BookLoan.objects.filter(returned_at__isnull=True),
                to_attr='open_loans_cache',
            )
        )
        qs = _search_books(qs, (params.get('search') or '').strip())
        shelf = params.get('shelf')
        if shelf and shelf.isdigit():
            qs = qs.filter(shelf_id=int(shelf))
        subject = (params.get('subject') or '').strip()
        if subject:
            qs = qs.filter(subject__icontains=subject)
        language = (params.get('language') or '').strip()
        if language:
            qs = qs.filter(language__icontains=language)
        condition = (params.get('condition') or '').strip()
        if condition in Book.Condition.values:
            qs = qs.filter(condition=condition)
        year_from = (params.get('year_from') or '').strip()
        if year_from.isdigit():
            qs = qs.filter(publication_year__gte=int(year_from))
        year_to = (params.get('year_to') or '').strip()
        if year_to.isdigit():
            qs = qs.filter(publication_year__lte=int(year_to))
        availability = (params.get('availability') or '').strip()
        if availability in ('available', 'loaned', 'unavailable'):
            qs = qs.annotate(
                has_open_loan=Exists(
                    BookLoan.objects.filter(
                        book=OuterRef('pk'), returned_at__isnull=True,
                    )
                )
            )
            if availability == 'available':
                qs = qs.filter(has_open_loan=False).exclude(
                    condition__in=Book.UNAVAILABLE_CONDITIONS,
                )
            elif availability == 'loaned':
                qs = qs.filter(has_open_loan=True).exclude(
                    condition__in=Book.UNAVAILABLE_CONDITIONS,
                )
            else:
                qs = qs.filter(condition__in=Book.UNAVAILABLE_CONDITIONS)
        ordering = {
            'call_number': ('call_number', 'title'),
            'title': ('title', 'call_number'),
            'authors': ('authors', 'title'),
            'shelf_position': ('shelf_position', 'id'),
            'created_at': ('created_at', 'id'),
            'recent': ('-created_at', '-id'),
        }.get((params.get('ordering') or '').strip(), ('call_number', 'title', 'copy_code'))
        return qs.order_by(*ordering)

    def perform_create(self, serializer):
        serializer.save(church=self.request.user.church)

    def perform_destroy(self, instance):
        if instance.loans.exists():
            raise ValidationError(
                'O livro possui empréstimos registrados e não pode ser excluído.'
            )
        instance.delete()

    @action(detail=False, methods=['post'], url_path='suggest-order', url_name='suggest-order')
    def suggest(self, request, pk=None):
        church = request.user.church
        if church is None:
            raise ValidationError('Você não tem uma igreja ativa.')
        serializer = SuggestOrderSerializer(
            data=request.data, context={'church': church},
        )
        serializer.is_valid(raise_exception=True)
        return Response(suggest_order(serializer.validated_data, church))


class BookLoanViewSet(OptionalPaginationMixin, viewsets.ModelViewSet):
    serializer_class = BookLoanSerializer
    permission_classes = [IsChurchRole(*LIBRARY_ROLES)]
    pagination_class = None

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['church'] = self.request.user.church
        return context

    def get_queryset(self):
        church = self.request.user.church
        if church is None:
            return BookLoan.objects.none()
        params = self.request.query_params
        qs = BookLoan.objects.filter(church=church).select_related(
            'book', 'member', 'created_by', 'returned_by',
        )
        search = (params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(book__title__icontains=search)
                | Q(book__isbn__icontains=search)
                | Q(book__copy_code__icontains=search)
                | Q(book__authors__icontains=search)
                | Q(borrower_name__icontains=search)
                | Q(borrower_phone__icontains=search)
                | Q(member__name__icontains=search)
            )
        status_filter = (params.get('status') or '').strip()
        today = timezone.localdate()
        if status_filter == 'returned':
            qs = qs.filter(returned_at__isnull=False)
        elif status_filter == 'overdue':
            qs = qs.filter(returned_at__isnull=True, expected_return__lt=today)
        elif status_filter == 'active':
            qs = qs.filter(returned_at__isnull=True, expected_return__gte=today)
        book = params.get('book')
        if book and book.isdigit():
            qs = qs.filter(book_id=int(book))
        borrower = (params.get('borrower') or '').strip()
        if borrower:
            qs = qs.filter(
                Q(borrower_name__icontains=borrower)
                | Q(member__name__icontains=borrower)
                | Q(borrower_phone__icontains=borrower)
            )
        due_from = _parse_date(params.get('due_from'))
        if due_from:
            qs = qs.filter(expected_return__gte=due_from)
        due_to = _parse_date(params.get('due_to'))
        if due_to:
            qs = qs.filter(expected_return__lte=due_to)
        return qs.annotate(
            open_group=Case(
                When(returned_at__isnull=True, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            open_due=Case(
                When(returned_at__isnull=True, then=F('expected_return')),
                default=Value(None),
                output_field=DateField(),
            ),
            closed_at=Case(
                When(returned_at__isnull=False, then=F('returned_at')),
                default=Value(None),
                output_field=DateTimeField(),
            ),
        ).order_by('open_group', 'open_due', '-closed_at', '-id')

    def perform_create(self, serializer):
        try:
            with transaction.atomic():
                serializer.save(
                    church=self.request.user.church, created_by=self.request.user,
                )
        except IntegrityError as error:
            raise ValidationError(
                {'book': ['Este livro já está emprestado e ainda não foi devolvido.']}
            ) from error

    def perform_update(self, serializer):
        try:
            with transaction.atomic():
                serializer.save(church=self.request.user.church)
        except IntegrityError as error:
            raise ValidationError(
                {'book': ['Este livro já está emprestado e ainda não foi devolvido.']}
            ) from error

    @action(detail=True, methods=['post'], url_path='return', url_name='return')
    def return_book(self, request, pk=None):
        loan = self.get_object()
        if loan.returned_at is not None:
            return Response(
                {'detail': 'Este empréstimo já foi devolvido.'},
                status=400,
            )
        loan.returned_at = timezone.now()
        loan.returned_by = request.user
        loan.save(update_fields=['returned_at', 'returned_by', 'updated_at'])
        return Response(self.get_serializer(loan).data)


class LibraryPublicLinkView(APIView):
    permission_classes = [IsChurchRole(*LIBRARY_ROLES)]

    def get(self, request):
        church = request.user.church
        if church is None:
            return Response(
                {'detail': 'Você não tem uma igreja ativa.'},
                status=400,
            )
        config, created = LibrarySettings.objects.get_or_create(church=church)
        config.ensure_public_hash()
        config.save(update_fields=['public_hash'])
        hash_value = config.public_hash
        return Response({
            'hash': hash_value,
            'url': f'{settings.FRONTEND_URL.rstrip("/")}/catalogo-livros/{hash_value}',
        })


class CatalogPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class PublicCatalogView(APIView):
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request, hash):
        config = LibrarySettings.objects.filter(
            public_hash=hash,
        ).select_related('church').first()
        if config is None:
            raise NotFound('Catálogo não encontrado.')
        church = config.church
        qs = Book.objects.filter(church=church).select_related('shelf').prefetch_related(
            Prefetch(
                'loans',
                queryset=BookLoan.objects.filter(returned_at__isnull=True),
                to_attr='open_loans_cache',
            )
        )
        qs = _search_books(qs, (request.query_params.get('search') or '').strip())
        availability = (request.query_params.get('availability') or '').strip().casefold()
        if availability in ('available', 'loaned'):
            qs = qs.annotate(
                has_open_loan=Exists(
                    BookLoan.objects.filter(
                        book=OuterRef('pk'), returned_at__isnull=True,
                    )
                )
            )
        if availability == 'available':
            qs = qs.filter(has_open_loan=False).exclude(
                condition__in=Book.UNAVAILABLE_CONDITIONS,
            )
        elif availability == 'loaned':
            qs = qs.filter(has_open_loan=True).exclude(
                condition__in=Book.UNAVAILABLE_CONDITIONS,
            )
        elif availability == 'unavailable':
            qs = qs.filter(condition__in=Book.UNAVAILABLE_CONDITIONS)
        books = list(qs)
        ordering = (request.query_params.get('ordering') or 'title').strip()
        reverse = ordering.startswith('-')
        field = ordering.lstrip('-')
        if field not in ('title', 'call_number', 'authors', 'publication_year'):
            field = 'title'
            reverse = False
        if field == 'publication_year':
            books.sort(
                key=lambda book: (
                    book.publication_year or 0,
                    natural_sort_key(book.title),
                    natural_sort_key(book.authors),
                    natural_sort_key(book.classification),
                ),
                reverse=reverse,
            )
        else:
            books.sort(
                key=lambda book: (
                    natural_sort_key(getattr(book, field) or ''),
                    natural_sort_key(book.title),
                    natural_sort_key(book.authors),
                    natural_sort_key(book.classification),
                ),
                reverse=reverse,
            )
        paginator = CatalogPagination()
        page = paginator.paginate_queryset(books, request, view=self)
        serializer = PublicBookSerializer(page, many=True, context={'request': request})
        response = paginator.get_paginated_response(serializer.data)
        response.data = {'church_name': church.name, **response.data}
        return response
