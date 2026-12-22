from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from accounts.models import Member

from .models import Book, BookLoan, Shelf, normalize_isbn


class ShelfSerializer(serializers.ModelSerializer):
    books_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Shelf
        fields = [
            'id', 'church', 'code', 'name', 'room', 'bookcase', 'shelf',
            'notes', 'is_active', 'books_count', 'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'church', 'created_at', 'updated_at']

    def _context_church(self):
        church = self.context.get('church')
        if church is None:
            request = self.context.get('request')
            church = getattr(getattr(request, 'user', None), 'church', None)
        return church

    def validate(self, attrs):
        code = (attrs.get('code') or '').strip()
        if not code and self.instance is None:
            raise serializers.ValidationError({'code': ['Informe o código da estante.']})
        if 'code' in attrs:
            attrs['code'] = code.upper()
        for field in ('name', 'room', 'bookcase', 'shelf', 'notes'):
            if field in attrs:
                attrs[field] = (attrs.get(field) or '').strip()
        church = self._context_church()
        if church is not None and 'code' in attrs:
            existing = Shelf.objects.filter(church=church, code__iexact=code)
            if self.instance is not None:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                raise serializers.ValidationError(
                    {'code': ['Já existe uma estante com este código.']}
                )
        return attrs


class BookSerializer(serializers.ModelSerializer):
    isbn_display = serializers.CharField(read_only=True)
    condition_display = serializers.CharField(
        source='get_condition_display', read_only=True,
    )
    call_number = serializers.CharField(read_only=True)
    cover_url = serializers.SerializerMethodField()
    shelf_name = serializers.CharField(
        source='shelf.name', read_only=True, default=None,
    )
    shelf_label = serializers.CharField(read_only=True)
    availability = serializers.CharField(read_only=True)
    current_loan = serializers.SerializerMethodField()
    cover = serializers.ImageField(required=False, allow_null=True)
    isbn = serializers.CharField(required=False, allow_blank=True)
    copy_code = serializers.CharField(required=False, allow_blank=True)

    class Meta:
        model = Book
        fields = [
            'id', 'church', 'title', 'subtitle', 'authors', 'isbn',
            'isbn_display', 'copy_code', 'publisher', 'edition',
            'publication_year', 'language', 'subject', 'pages', 'acquired_at',
            'acquisition_source', 'value', 'condition', 'condition_display',
            'notes', 'cover', 'cover_url', 'classification', 'cutter',
            'call_number', 'shelf', 'shelf_name', 'shelf_label',
            'shelf_position', 'availability', 'current_loan', 'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id', 'church', 'isbn_display', 'condition_display', 'call_number',
            'cover_url', 'shelf_name', 'shelf_label', 'availability',
            'current_loan', 'created_at', 'updated_at',
        ]

    def _context_church(self):
        church = self.context.get('church')
        if church is None:
            request = self.context.get('request')
            church = getattr(getattr(request, 'user', None), 'church', None)
        if church is None and self.instance is not None:
            church = self.instance.church
        return church

    def validate_isbn(self, value):
        if not value:
            return ''
        try:
            return normalize_isbn(value)
        except DjangoValidationError as error:
            raise serializers.ValidationError(
                error.message_dict.get('isbn', error.messages)
            ) from error

    def validate_copy_code(self, value):
        return (value or '').strip().upper()

    def validate_shelf(self, value):
        church = self._context_church()
        if value is not None and church is not None and value.church_id != church.id:
            raise serializers.ValidationError(
                'A estante selecionada não pertence a esta igreja.'
            )
        return value

    def validate(self, attrs):
        title = (attrs.get('title') or '').strip()
        if not title and self.instance is None:
            raise serializers.ValidationError({'title': ['Informe o título do livro.']})
        if 'title' in attrs:
            attrs['title'] = title
        for field in (
            'subtitle', 'authors', 'publisher', 'edition', 'language',
            'subject', 'acquisition_source', 'notes', 'classification', 'cutter',
        ):
            if field in attrs:
                attrs[field] = (attrs.get(field) or '').strip()
        if 'classification' in attrs:
            attrs['classification'] = attrs['classification'].upper()
        if 'cutter' in attrs:
            attrs['cutter'] = attrs['cutter'].upper()

        church = self._context_church()
        copy_code = attrs.get('copy_code')
        if not copy_code and self.instance is None:
            used = set(
                Book.objects.filter(church=church).values_list('copy_code', flat=True)
            )
            number = 1
            while f'LIV-{number:04d}' in used:
                number += 1
            copy_code = f'LIV-{number:04d}'
            attrs['copy_code'] = copy_code
        if copy_code and church is not None:
            existing = Book.objects.filter(church=church, copy_code__iexact=copy_code)
            if self.instance is not None:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                raise serializers.ValidationError(
                    {'copy_code': ['Já existe uma cópia com este código.']}
                )
        return attrs

    def get_cover_url(self, obj):
        if not obj.cover:
            return None
        try:
            url = obj.cover.url
        except ValueError:
            return None
        request = self.context.get('request')
        return request.build_absolute_uri(url) if request else url

    def get_current_loan(self, obj):
        loan = obj.current_open_loan()
        if loan is None:
            return None
        return {
            'loan_id': loan.id,
            'borrower_display': loan.borrower_display,
            'borrowed_at': loan.borrowed_at.isoformat(),
            'expected_return': loan.expected_return.isoformat(),
        }


class BookLoanSerializer(serializers.ModelSerializer):
    book_title = serializers.CharField(source='book.title', read_only=True)
    book_isbn = serializers.CharField(source='book.isbn', read_only=True)
    book_call_number = serializers.CharField(source='book.call_number', read_only=True)
    member_name = serializers.CharField(
        source='member.name', read_only=True, default=None,
    )
    borrower_display = serializers.CharField(read_only=True)
    contact_phone = serializers.CharField(read_only=True)
    whatsapp_url = serializers.CharField(read_only=True)
    status = serializers.CharField(source='status_on', read_only=True)
    created_by_name = serializers.SerializerMethodField()
    returned_by_name = serializers.SerializerMethodField()
    borrower_name = serializers.CharField(required=False, allow_blank=True)
    borrower_phone = serializers.CharField(required=False, allow_blank=True)
    member = serializers.PrimaryKeyRelatedField(
        queryset=Member.objects.all(), required=False, allow_null=True,
    )

    class Meta:
        model = BookLoan
        fields = [
            'id', 'book', 'book_title', 'book_isbn', 'book_call_number',
            'member', 'member_name', 'borrower_name', 'borrower_phone',
            'borrower_display', 'contact_phone', 'whatsapp_url', 'borrowed_at',
            'expected_return', 'returned_at', 'notes', 'status',
            'created_by_name', 'returned_by_name', 'created_at', 'updated_at',
        ]
        read_only_fields = [
            'id', 'book_title', 'book_isbn', 'book_call_number', 'member_name',
            'borrower_display', 'contact_phone', 'whatsapp_url', 'returned_at',
            'status', 'created_by_name', 'returned_by_name', 'created_at',
            'updated_at',
        ]

    def _context_church(self):
        church = self.context.get('church')
        if church is None:
            request = self.context.get('request')
            church = getattr(getattr(request, 'user', None), 'church', None)
        if church is None and self.instance is not None:
            church = self.instance.church
        return church

    def get_created_by_name(self, obj):
        return obj.created_by.name if obj.created_by_id else None

    def get_returned_by_name(self, obj):
        return obj.returned_by.name if obj.returned_by_id else None

    def validate(self, attrs):
        instance = self.instance
        church = self._context_church()
        book = attrs.get('book', getattr(instance, 'book', None) if instance else None)
        if book is None:
            raise serializers.ValidationError({'book': ['Informe o livro emprestado.']})
        if church is not None and book.church_id != church.id:
            raise serializers.ValidationError(
                {'book': ['O livro não pertence a esta igreja.']}
            )

        member_given = 'member' in attrs
        member = attrs.get('member')
        if not member_given and instance is not None:
            member = instance.member
        if member is not None and church is not None and member.church_id != church.id:
            raise serializers.ValidationError(
                {'member': ['O membro não pertence a esta igreja.']}
            )

        borrower = (attrs.get('borrower_name') or '').strip()
        if 'borrower_name' in attrs:
            attrs['borrower_name'] = borrower
        if instance is None and member is None and not borrower:
            raise serializers.ValidationError(
                {'borrower_name': ['Informe o tomador (membro ou nome livre).']}
            )
        if 'borrower_phone' in attrs:
            attrs['borrower_phone'] = (attrs.get('borrower_phone') or '').strip()
        if 'notes' in attrs:
            attrs['notes'] = (attrs.get('notes') or '').strip()

        borrowed_at = attrs.get(
            'borrowed_at', getattr(instance, 'borrowed_at', None) if instance else None,
        )
        expected_return = attrs.get(
            'expected_return',
            getattr(instance, 'expected_return', None) if instance else None,
        )
        if borrowed_at and expected_return and expected_return < borrowed_at:
            raise serializers.ValidationError(
                {'expected_return': ['A devolução prevista deve ser maior ou igual à data do empréstimo.']}
            )
        if instance is None or 'book' in attrs:
            if book.condition in Book.UNAVAILABLE_CONDITIONS:
                raise serializers.ValidationError(
                    {'book': ['Este livro está perdido ou descartado e não pode ser emprestado.']}
                )
        conflict = BookLoan.objects.filter(
            church=church, book=book, returned_at__isnull=True,
        ).exclude(pk=instance.pk if instance else None)
        if conflict.exists():
            raise serializers.ValidationError(
                {'book': ['Este livro já está emprestado e ainda não foi devolvido.']}
            )
        return attrs


class SuggestOrderSerializer(serializers.Serializer):
    shelf = serializers.IntegerField(required=False, allow_null=True)
    classification = serializers.CharField(required=False, allow_blank=True)
    cutter = serializers.CharField(required=False, allow_blank=True)
    authors = serializers.CharField(required=False, allow_blank=True)
    title = serializers.CharField(required=False, allow_blank=True)
    subject = serializers.CharField(required=False, allow_blank=True)

    def validate_shelf(self, value):
        church = self.context.get('church')
        if value is None:
            return value
        if church is None or not Shelf.objects.filter(id=value, church=church).exists():
            raise serializers.ValidationError('A estante não pertence a esta igreja.')
        return value


class ReorderSerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.IntegerField(), required=True, allow_empty=True,
    )

    def validate_ids(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError('A lista de livros contém IDs repetidos.')
        return value


class PublicBookSerializer(serializers.ModelSerializer):
    isbn_display = serializers.CharField(read_only=True)
    shelf_label = serializers.CharField(read_only=True)
    availability = serializers.CharField(read_only=True)

    class Meta:
        model = Book
        fields = [
            'title', 'authors', 'isbn', 'isbn_display', 'publisher', 'edition',
            'publication_year', 'classification', 'cutter', 'call_number',
            'shelf_label', 'availability',
        ]
        read_only_fields = [
            'title', 'authors', 'isbn', 'isbn_display', 'publisher', 'edition',
            'publication_year', 'classification', 'cutter', 'call_number',
            'shelf_label', 'availability',
        ]
