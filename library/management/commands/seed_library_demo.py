from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import Church

from library.models import Book, BookLoan, Shelf
from library.services import cdd_for_subject, cutter_for_authors


BOOK_COUNT = 120
LOAN_COUNT = 24
BOOK_MARKER = '[seed_library_demo]'
LOAN_MARKER = '[seed_library_demo loan]'
SHELF_DEFINITIONS = (
    ('A', 'Teologia e Bíblia', 'Bíblia e teologia cristã'),
    ('B', 'História e Cultura', 'História da comunidade'),
    ('C', 'Educação e Ministério', 'Educação e ensino comunitário'),
    ('D', 'Literatura e Referência', 'Literatura de exemplo'),
)


class Command(BaseCommand):
    help = (
        'Cria/atualiza 120 livros demonstrativos, 4 estantes e 24 empréstimos '
        'na igreja especificada. Permitido apenas em SQLite com DEBUG ativo.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--church-id',
            type=int,
            required=True,
            help='ID da igreja ativa que receberá os dados demonstrativos.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Valida o destino e mostra o volume planejado sem gravar dados.',
        )

    def handle(self, *args, **options):
        if connection.vendor != 'sqlite' or not settings.DEBUG:
            raise CommandError(
                'Seed bloqueado: use somente um banco SQLite local com DEBUG=True.'
            )

        church = Church.objects.filter(
            pk=options['church_id'],
            status='ACTIVE',
        ).first()
        if church is None:
            raise CommandError(
                f'Igreja ativa com ID {options["church_id"]} não encontrada.'
            )

        if options['dry_run']:
            self.stdout.write(
                f'Prévia: igreja ID {church.pk}; 4 estantes, '
                f'{BOOK_COUNT} livros e {LOAN_COUNT} empréstimos.'
            )
            return

        with transaction.atomic():
            shelves, shelf_created = self._seed_shelves(church)
            books, books_created = self._seed_books(church, shelves)
            loans_created = self._seed_loans(church, books)

        self.stdout.write(self.style.SUCCESS(
            f'Biblioteca demonstrativa instalada na igreja ID {church.pk}: '
            f'{len(shelves)} estantes ({shelf_created} novas), '
            f'{len(books)} livros ({books_created} novos) e '
            f'{LOAN_COUNT} empréstimos ({loans_created} novos).'
        ))

    def _seed_shelves(self, church):
        shelves = []
        created_count = 0
        for letter, name, subject in SHELF_DEFINITIONS:
            shelf, created = Shelf.objects.update_or_create(
                church=church,
                code=f'LIB-TEST-{church.pk}-{letter}',
                defaults={
                    'name': f'{name} (teste)',
                    'room': 'Sala de leitura (teste)',
                    'bookcase': f'Estante {letter}',
                    'shelf': '1',
                    'notes': f'Estante demonstrativa: {subject}.',
                    'is_active': True,
                },
            )
            shelves.append(shelf)
            created_count += int(created)
        return shelves, created_count

    def _seed_books(self, church, shelves):
        books = []
        created_count = 0
        today = timezone.localdate()
        for number in range(1, BOOK_COUNT + 1):
            shelf_index = (number - 1) // 30
            letter, _, subject = SHELF_DEFINITIONS[shelf_index]
            authors = f'Silva, Autor de Teste {((number - 1) % 40) + 1:02d}'
            classification = cdd_for_subject(subject)
            book, created = Book.objects.update_or_create(
                church=church,
                copy_code=f'LIB-TEST-{church.pk}-{number:03d}',
                defaults={
                    'title': f'Livro de Teste {number:03d}: {subject}',
                    'subtitle': f'Volume demonstrativo {number:03d}',
                    'authors': authors,
                    'isbn': '',
                    'publisher': 'Editora de Exemplo',
                    'edition': '1ª edição',
                    'publication_year': 2000 + number % 27,
                    'language': 'Português',
                    'subject': subject,
                    'pages': 100 + number % 350,
                    'acquired_at': today - timedelta(days=number * 3),
                    'acquisition_source': 'Acervo de teste',
                    'value': Decimal('29.90') + Decimal(number % 20),
                    'condition': (
                        Book.Condition.NEW if number % 9 == 0
                        else Book.Condition.GOOD
                    ),
                    'notes': BOOK_MARKER,
                    'classification': classification,
                    'cutter': cutter_for_authors(authors),
                    'shelf': shelves[shelf_index],
                    'shelf_position': (number - 1) % 30 + 1,
                },
            )
            books.append(book)
            created_count += int(created)
        return books, created_count

    def _seed_loans(self, church, books):
        today = timezone.localdate()
        returned_at = timezone.make_aware(
            datetime.combine(today - timedelta(days=4), time(hour=12)),
        )
        created_count = 0
        for number in range(1, LOAN_COUNT + 1):
            if number <= 8:
                expected_return = today + timedelta(days=14)
                returned_value = None
            elif number <= 16:
                expected_return = today - timedelta(days=7)
                returned_value = None
            else:
                expected_return = today - timedelta(days=10)
                returned_value = returned_at

            _, created = BookLoan.objects.update_or_create(
                church=church,
                book=books[number - 1],
                notes=LOAN_MARKER,
                defaults={
                    'member': None,
                    'borrower_name': f'Leitor de Teste {number:02d}',
                    'borrower_phone': '',
                    'borrowed_at': today - timedelta(days=21),
                    'expected_return': expected_return,
                    'returned_at': returned_value,
                    'created_by': None,
                    'returned_by': None,
                },
            )
            created_count += int(created)
        return created_count
