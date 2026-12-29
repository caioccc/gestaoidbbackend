from datetime import timedelta
from io import StringIO

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.factories import (
    make_church,
    make_member,
    make_user_with_membership,
)
from accounts.models import ChurchMembership
from library.models import (
    Book,
    BookLoan,
    LibrarySettings,
    Shelf,
    natural_sort_key,
    normalize_isbn,
)
from library.services import cdd_for_subject, cutter_for_authors


VALID_ISBN_13 = '9780201379624'
VALID_ISBN_10 = '080442957X'


class LibraryTestMixin:
    def make_book(self, church, **extra):
        defaults = {
            'church': church,
            'title': 'Livro de Teste',
            'authors': 'Silva, João',
            'copy_code': f'LIV-{Book.objects.filter(church=church).count() + 1:04d}',
            'classification': '230',
            'cutter': 'S43',
        }
        defaults.update(extra)
        return Book.objects.create(**defaults)

    def make_loan(self, church, book, **extra):
        defaults = {
            'church': church,
            'book': book,
            'borrower_name': 'Leitor Teste',
            'borrowed_at': timezone.localdate(),
            'expected_return': timezone.localdate() + timedelta(days=3),
        }
        defaults.update(extra)
        return BookLoan.objects.create(**defaults)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client


class ShelfApiTests(TestCase, LibraryTestMixin):
    def setUp(self):
        self.church = make_church('Igreja Biblioteca')
        self.other_church = make_church('Igreja Alheia')
        self.user = make_user_with_membership(
            'secretaria@library.test', self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.client = self.client_for(self.user)
        self.shelf = Shelf.objects.create(
            church=self.church, code='A1', name='Estante A1',
            room='Sala 1', bookcase='E1', shelf='2',
        )

    def test_crud_and_plain_list(self):
        response = self.client.get(reverse('library-shelf-list'))
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.data, list)
        self.assertEqual([item['code'] for item in response.data], ['A1'])

        created = self.client.post(reverse('library-shelf-list'), {
            'code': 'a2', 'name': 'Estante A2', 'room': 'Sala 1',
        })
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data['church'], self.church.id)
        self.assertEqual(created.data['code'], 'A2')

        detail = reverse('library-shelf-detail', args=[created.data['id']])
        updated = self.client.patch(detail, {'name': 'Estante A2 Nova'})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.data['name'], 'Estante A2 Nova')
        self.assertEqual(self.client.delete(detail).status_code, 204)

    def test_duplicate_code_is_case_insensitive(self):
        response = self.client.post(reverse('library-shelf-list'), {
            'code': 'a1', 'name': 'Duplicada',
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn('code', response.data)

    def test_search_and_optional_pagination(self):
        Shelf.objects.create(church=self.church, code='B1', name='Estante B1')
        response = self.client.get(reverse('library-shelf-list'), {'search': 'B1'})
        self.assertEqual([item['code'] for item in response.data], ['B1'])

        for index in range(3):
            Shelf.objects.create(
                church=self.church, code=f'C{index}', name=f'Estante C{index}',
            )
        plain = self.client.get(reverse('library-shelf-list'))
        self.assertIsInstance(plain.data, list)
        paginated = self.client.get(
            reverse('library-shelf-list'),
            {'paginate': '1', 'page_size': 2},
        )
        self.assertEqual(set(paginated.data) - {'count', 'next', 'previous', 'results'}, set())
        self.assertEqual(paginated.data['count'], 5)
        self.assertEqual(len(paginated.data['results']), 2)

    def test_scope_by_church(self):
        foreign = Shelf.objects.create(
            church=self.other_church, code='X1', name='Estante Alheia',
        )
        detail = reverse('library-shelf-detail', args=[foreign.id])
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.patch(detail, {'name': 'Invasão'}).status_code, 404)
        self.assertEqual(self.client.delete(detail).status_code, 404)
        self.assertEqual(
            [item['id'] for item in self.client.get(reverse('library-shelf-list')).data],
            [self.shelf.id],
        )


class BookApiTests(TestCase, LibraryTestMixin):
    def setUp(self):
        self.church = make_church('Igreja Livros')
        self.other_church = make_church('Igreja Outros Livros')
        self.user = make_user_with_membership(
            'admin@library.test', self.church,
            ChurchMembership.Role.ADMIN_TECNICO,
        )
        self.client = self.client_for(self.user)
        self.shelf = Shelf.objects.create(
            church=self.church, code='A1', name='Estante A1', room='Sala 1',
        )
        self.book = self.make_book(
            self.church, title='Teologia Sistemática', shelf=self.shelf,
            subject='Teologia', publication_year=2020,
        )

    def test_serializer_fields_and_auto_copy_code(self):
        payload = {
            'title': 'Novo Livro', 'authors': 'Souza, Ana',
            'isbn': VALID_ISBN_13, 'classification': '230', 'cutter': 'S43',
            'shelf': self.shelf.id,
        }
        response = self.client.post(reverse('library-book-list'), payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['copy_code'], 'LIV-0002')
        self.assertEqual(response.data['isbn'], VALID_ISBN_13)
        self.assertEqual(response.data['isbn_display'], '978-0-201-37962-4')
        self.assertEqual(response.data['call_number'], '230 S43')
        self.assertEqual(response.data['availability'], 'available')
        self.assertEqual(response.data['shelf_name'], 'Estante A1')
        self.assertIn('Sala 1', response.data['shelf_label'])
        self.assertIsNone(response.data['current_loan'])
        self.assertEqual(
            set(response.data),
            {
                'id', 'church', 'title', 'subtitle', 'authors', 'isbn',
                'isbn_display', 'copy_code', 'publisher', 'edition',
                'publication_year', 'language', 'subject', 'pages',
                'acquired_at', 'acquisition_source', 'value', 'condition',
                'condition_display', 'notes', 'cover', 'cover_url',
                'classification', 'cutter', 'call_number', 'shelf',
                'shelf_name', 'shelf_label', 'shelf_position', 'availability',
                'current_loan', 'created_at', 'updated_at',
            },
        )
        duplicate = self.client.post(reverse('library-book-list'), {
            'title': 'Outro Livro', 'copy_code': 'liv-0002',
        })
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn('copy_code', duplicate.data)

    def test_isbn_validation(self):
        self.assertEqual(normalize_isbn('0-8044-2957-X'), VALID_ISBN_10)
        self.assertEqual(normalize_isbn('978-0-201-37962-4'), VALID_ISBN_13)
        valid = self.client.post(reverse('library-book-list'), {
            'title': 'ISBN Dez', 'isbn': '0-8044-2957-X',
        })
        self.assertEqual(valid.status_code, 201)
        self.assertEqual(valid.data['isbn'], VALID_ISBN_10)
        for value in ('123', '9780201379625', '0804429570'):
            with self.subTest(isbn=value):
                response = self.client.post(reverse('library-book-list'), {
                    'title': 'ISBN Inválido', 'isbn': value,
                })
                self.assertEqual(response.status_code, 400)
                self.assertIn('isbn', response.data)

    def test_search_filters_pagination_and_ordering(self):
        second = self.make_book(
            self.church, title='História do Brasil',
            authors='Lima, Pedro', subject='História', language='PT-BR',
            copy_code='LIV-0100', publication_year=2010,
            classification='900', cutter='L10',
        )
        response = self.client.get(
            reverse('library-book-list'), {'search': 'História'},
        )
        self.assertEqual([item['id'] for item in response.data], [second.id])
        response = self.client.get(reverse('library-book-list'), {
            'subject': 'História', 'language': 'PT-BR',
            'year_from': '2000', 'year_to': '2020', 'condition': 'GOOD',
        })
        self.assertEqual([item['id'] for item in response.data], [second.id])
        response = self.client.get(reverse('library-book-list'), {
            'shelf': self.shelf.id,
        })
        self.assertEqual([item['id'] for item in response.data], [self.book.id])
        response = self.client.get(reverse('library-book-list'), {
            'ordering': 'recent', 'paginate': '1', 'page_size': 1,
        })
        self.assertEqual(response.data['count'], 2)
        self.assertEqual(response.data['results'][0]['id'], second.id)
        invalid = self.client.get(reverse('library-book-list'), {
            'ordering': 'unknown;drop',
        })
        self.assertEqual(invalid.status_code, 200)

    def test_availability_filters_and_current_loan(self):
        loan = self.make_loan(self.church, self.book)
        loaned = self.client.get(
            reverse('library-book-list'), {'availability': 'loaned'},
        )
        self.assertEqual([item['id'] for item in loaned.data], [self.book.id])
        self.assertEqual(loaned.data[0]['availability'], 'loaned')
        self.assertEqual(loaned.data[0]['current_loan']['loan_id'], loan.id)
        self.assertEqual(
            loaned.data[0]['current_loan']['borrower_display'], 'Leitor Teste',
        )
        available = self.client.get(
            reverse('library-book-list'), {'availability': 'available'},
        )
        self.assertEqual(available.data, [])
        self.book.condition = Book.Condition.LOST
        self.book.save(update_fields=['condition'])
        loan.returned_at = timezone.now()
        loan.save(update_fields=['returned_at'])
        unavailable = self.client.get(
            reverse('library-book-list'), {'availability': 'unavailable'},
        )
        self.assertEqual([item['id'] for item in unavailable.data], [self.book.id])

    def test_scope_and_delete_with_loans(self):
        foreign = self.make_book(self.other_church, title='Livro Alheio')
        detail = reverse('library-book-detail', args=[foreign.id])
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.patch(detail, {'title': 'Invasão'}).status_code, 404)
        self.assertEqual(self.client.delete(detail).status_code, 404)

        self.make_loan(self.church, self.book)
        blocked = self.client.delete(
            reverse('library-book-detail', args=[self.book.id]),
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertTrue(Book.objects.filter(pk=self.book.pk).exists())

    def test_natural_sort_key(self):
        self.assertLess(natural_sort_key('LIV-2'), natural_sort_key('LIV-10'))
        self.assertLess(natural_sort_key('230 S43'), natural_sort_key('230 S100'))


class LoanApiTests(TestCase, LibraryTestMixin):
    def setUp(self):
        self.church = make_church('Igreja Empréstimos')
        self.other_church = make_church('Igreja Alheia')
        self.user = make_user_with_membership(
            'tesoureiro@library.test', self.church,
            ChurchMembership.Role.TESOUREIRO,
        )
        self.client = self.client_for(self.user)
        self.book = self.make_book(self.church, title='Livro Emprestado')
        self.member = make_member(self.church, name='Maria Membra', phone='83999998888')

    def payload(self, **extra):
        defaults = {
            'book': self.book.id,
            'borrowed_at': timezone.localdate().isoformat(),
            'expected_return': (timezone.localdate() + timedelta(days=2)).isoformat(),
            'borrower_name': 'João Leitor',
        }
        defaults.update(extra)
        return defaults

    def test_serializer_fields_and_create(self):
        response = self.client.post(reverse('library-loan-list'), self.payload())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            set(response.data),
            {
                'id', 'book', 'book_title', 'book_isbn', 'book_call_number',
                'member', 'member_name', 'borrower_name', 'borrower_phone',
                'borrower_display', 'contact_phone', 'whatsapp_url',
                'borrowed_at', 'expected_return', 'returned_at', 'notes',
                'status', 'created_by_name', 'returned_by_name', 'created_at',
                'updated_at',
            },
        )
        self.assertEqual(response.data['status'], 'active')
        self.assertEqual(response.data['borrower_display'], 'João Leitor')
        self.assertEqual(response.data['created_by_name'], self.user.name)
        self.assertEqual(response.data['book_call_number'], self.book.call_number)

    def test_member_borrower_and_whatsapp(self):
        response = self.client.post(reverse('library-loan-list'), self.payload(
            borrower_name='', member=self.member.id,
        ))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['borrower_display'], 'Maria Membra')
        self.assertEqual(response.data['contact_phone'], '83999998888')
        self.assertTrue(response.data['whatsapp_url'].startswith('https://wa.me/5583999998888'))

    def test_validation_rules(self):
        invalid_cases = (
            self.payload(borrower_name='', member=None),
            self.payload(
                expected_return=(timezone.localdate() - timedelta(days=1)).isoformat(),
            ),
            self.payload(book=999999),
            self.payload(member=999999),
        )
        for payload in invalid_cases:
            with self.subTest(payload=payload):
                response = self.client.post(
                    reverse('library-loan-list'), payload, format='json',
                )
                self.assertEqual(response.status_code, 400)

        lost = self.make_book(
            self.church, title='Livro Perdido', copy_code='LIV-0500',
            condition=Book.Condition.LOST,
        )
        response = self.client.post(reverse('library-loan-list'), self.payload(book=lost.id))
        self.assertEqual(response.status_code, 400)

        foreign_book = self.make_book(self.other_church, title='Livro Alheio')
        response = self.client.post(
            reverse('library-loan-list'), self.payload(book=foreign_book.id),
        )
        self.assertEqual(response.status_code, 400)

        foreign_member = make_member(self.other_church, name='Membro Alheio')
        response = self.client.post(
            reverse('library-loan-list'), self.payload(member=foreign_member.id),
        )
        self.assertEqual(response.status_code, 400)

    def test_double_loan_and_idempotent_return(self):
        first = self.client.post(reverse('library-loan-list'), self.payload())
        self.assertEqual(first.status_code, 201)
        second = self.client.post(reverse('library-loan-list'), self.payload())
        self.assertEqual(second.status_code, 400)
        self.assertIn('book', second.data)

        detail = reverse('library-loan-detail', args=[first.data['id']])
        returned = self.client.post(
            reverse('library-loan-return', args=[first.data['id']]),
        )
        self.assertEqual(returned.status_code, 200)
        self.assertEqual(returned.data['status'], 'returned')
        self.assertEqual(returned.data['returned_by_name'], self.user.name)
        again = self.client.post(
            reverse('library-loan-return', args=[first.data['id']]),
        )
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self.client.get(detail).status_code, 200)

        reopened = self.client.post(reverse('library-loan-list'), self.payload())
        self.assertEqual(reopened.status_code, 201)

    def test_filters_ordering_and_scope(self):
        first = self.make_loan(
            self.church, self.book,
            borrower_name='João Leitor',
            expected_return=timezone.localdate() - timedelta(days=1),
        )
        other_book = self.make_book(
            self.church, title='Outro Livro', copy_code='LIV-0200',
        )
        second = self.make_loan(
            self.church, other_book,
            expected_return=timezone.localdate() + timedelta(days=5),
        )
        response = self.client.get(reverse('library-loan-list'))
        self.assertEqual([item['id'] for item in response.data], [first.id, second.id])

        response = self.client.get(reverse('library-loan-list'), {'status': 'overdue'})
        self.assertEqual([item['id'] for item in response.data], [first.id])
        response = self.client.get(reverse('library-loan-list'), {
            'status': 'active', 'book': other_book.id,
        })
        self.assertEqual([item['id'] for item in response.data], [second.id])
        response = self.client.get(reverse('library-loan-list'), {
            'borrower': 'João', 'due_from': (timezone.localdate() - timedelta(days=10)).isoformat(),
        })
        self.assertEqual([item['id'] for item in response.data], [first.id])
        response = self.client.get(reverse('library-loan-list'), {'paginate': '1'})
        self.assertEqual(response.data['count'], 2)

        foreign_loan = self.make_loan(
            self.other_church, self.make_book(self.other_church, title='Alheio'),
        )
        self.assertEqual(
            self.client.get(
                reverse('library-loan-detail', args=[foreign_loan.id]),
            ).status_code,
            404,
        )


class LibraryOrderingTests(TestCase, LibraryTestMixin):
    def setUp(self):
        self.church = make_church('Igreja Sugestões')
        self.user = make_user_with_membership(
            'lider@library.test', self.church, ChurchMembership.Role.LIDER,
        )
        self.client = self.client_for(self.user)
        self.shelf = Shelf.objects.create(
            church=self.church, code='A1', name='Estante A1',
        )

    def test_cdd_and_cutter_heuristics(self):
        self.assertEqual(cdd_for_subject('Teologia'), '230')
        self.assertEqual(cdd_for_subject('História do Brasil'), '900')
        self.assertEqual(cdd_for_subject('Assunto desconhecido'), '000')
        self.assertEqual(cutter_for_authors('Silva, João'), 'S43')
        self.assertEqual(cutter_for_authors('João da Silva')[0], 'S')

    def test_suggest_order_uses_subject_last_shelf_and_position(self):
        self.make_book(
            self.church, title='Teologia A', copy_code='LIV-0001',
            classification='230', cutter='S10', shelf=self.shelf,
        )
        response = self.client.post(
            reverse('library-book-suggest-order'),
            {
                'shelf': self.shelf.id, 'classification': '', 'cutter': '',
                'authors': 'Silva, João', 'title': 'Teologia B',
                'subject': 'Teologia',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['classification'], '230')
        self.assertEqual(response.data['cutter'], 'S43')
        self.assertEqual(response.data['call_number'], '230 S43')
        self.assertEqual(response.data['shelf'], self.shelf.id)
        self.assertEqual(response.data['shelf_name'], 'Estante A1')
        self.assertEqual(response.data['shelf_position'], 2)
        self.assertEqual(response.data['natural_sort_key'], natural_sort_key('230 S43'))
        self.assertIn('estante', response.data['reason'])

    def test_suggest_order_without_shelf_uses_last_used(self):
        self.make_book(
            self.church, title='Obra Antiga', copy_code='LIV-0001',
            classification='900', shelf=self.shelf,
        )
        response = self.client.post(
            reverse('library-book-suggest-order'),
            {'title': 'Nova Obra', 'subject': 'História'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['shelf'], self.shelf.id)
        self.assertEqual(response.data['classification'], '900')

    def test_reorder_assigns_positions(self):
        books = [
            self.make_book(self.church, title=f'Livro {index}', shelf=self.shelf)
            for index in range(3)
        ]
        ids = [book.id for book in reversed(books)]
        response = self.client.post(
            reverse('library-shelf-reorder', args=[self.shelf.id]),
            {'ids': ids},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item['id'] for item in response.data], ids,
        )
        self.assertEqual(
            [item['shelf_position'] for item in response.data], [1, 2, 3],
        )
        invalid = self.client.post(
            reverse('library-shelf-reorder', args=[self.shelf.id]),
            {'ids': [books[0].id, 999999, books[1].id]},
            format='json',
        )
        self.assertEqual(invalid.status_code, 400)


class PublicCatalogTests(TestCase, LibraryTestMixin):
    def setUp(self):
        self.church = make_church('Igreja Catálogo')
        self.user = make_user_with_membership(
            'secretaria@public.test', self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.client = self.client_for(self.user)
        self.shelf = Shelf.objects.create(
            church=self.church, code='A1', name='Estante A1', room='Sala 1',
        )
        self.book = self.make_book(
            self.church, title='Livro 2', shelf=self.shelf,
            isbn=VALID_ISBN_13, publisher='Editora Teste',
        )
        self.second = self.make_book(
            self.church, title='Livro 10', copy_code='LIV-0002',
        )

    def test_public_link_hash_is_stable(self):
        url = reverse('library-public-link')
        first = self.client.get(url)
        second = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data['hash'], second.data['hash'])
        self.assertEqual(
            first.data['url'],
            f"{settings.FRONTEND_URL.rstrip('/')}/catalogo-livros/{first.data['hash']}",
        )
        self.assertEqual(LibrarySettings.objects.filter(church=self.church).count(), 1)
        self.assertEqual(
            LibrarySettings.objects.get(church=self.church).public_hash,
            first.data['hash'],
        )

    def test_public_catalog_payload_and_ordering(self):
        hash_value = self.client.get(reverse('library-public-link')).data['hash']
        public = APIClient()
        response = public.get(
            reverse('library-public-catalog', args=[hash_value]),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['church_name'], self.church.name)
        self.assertEqual(response.data['count'], 2)
        self.assertEqual(
            [item['title'] for item in response.data['results']],
            ['Livro 2', 'Livro 10'],
        )
        self.assertEqual(
            set(response.data['results'][0]),
            {
                'title', 'authors', 'isbn', 'isbn_display', 'publisher',
                'edition', 'publication_year', 'classification', 'cutter',
                'call_number', 'shelf_label', 'availability',
            },
        )
        serialized = str(response.data)
        for sensitive in ('borrower', 'expected_return', 'notes', 'Leitor', 'created_by'):
            self.assertNotIn(sensitive, serialized)

        found = public.get(
            reverse('library-public-catalog', args=[hash_value]),
            {'search': 'Livro 10'},
        )
        self.assertEqual(found.data['count'], 1)
        paged = public.get(
            reverse('library-public-catalog', args=[hash_value]),
            {'page': 2, 'page_size': 1},
        )
        self.assertEqual(paged.data['results'][0]['title'], 'Livro 10')

    def test_public_catalog_filters_by_availability(self):
        loaned = self.second
        self.make_loan(self.church, loaned)
        unavailable = self.make_book(
            self.church, title='Livro indisponível', copy_code='LIV-0003',
            condition=Book.Condition.LOST,
        )
        hash_value = self.client.get(reverse('library-public-link')).data['hash']
        public = APIClient()

        available = public.get(
            reverse('library-public-catalog', args=[hash_value]),
            {'availability': 'available'},
        )
        self.assertEqual(
            [book['title'] for book in available.data['results']],
            [self.book.title],
        )
        loaned_response = public.get(
            reverse('library-public-catalog', args=[hash_value]),
            {'availability': 'loaned'},
        )
        self.assertEqual(
            [book['title'] for book in loaned_response.data['results']],
            [loaned.title],
        )
        unavailable_response = public.get(
            reverse('library-public-catalog', args=[hash_value]),
            {'availability': 'unavailable'},
        )
        self.assertEqual(
            [book['title'] for book in unavailable_response.data['results']],
            [unavailable.title],
        )

    def test_invalid_hash_returns_404_and_requires_no_auth(self):
        response = APIClient().get(
            reverse('library-public-catalog', args=['hash-invalido']),
        )
        self.assertEqual(response.status_code, 404)


class LibraryRoleTests(TestCase, LibraryTestMixin):
    def setUp(self):
        self.church = make_church('Igreja Papéis')
        self.lider = make_user_with_membership(
            'lider@roles.test', self.church, ChurchMembership.Role.LIDER,
        )
        self.membro = make_user_with_membership(
            'membro@roles.test', self.church, ChurchMembership.Role.MEMBRO,
        )
        self.pastor = make_user_with_membership(
            'pastor@roles.test', self.church, ChurchMembership.Role.PASTOR,
        )

    def test_lider_can_manage_and_member_cannot(self):
        client = self.client_for(self.lider)
        response = client.post(reverse('library-shelf-list'), {
            'code': 'L1', 'name': 'Estante do Líder',
        })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(client.get(reverse('library-book-list')).status_code, 200)
        self.assertEqual(client.get(reverse('library-public-link')).status_code, 200)

        member_client = self.client_for(self.membro)
        self.assertEqual(member_client.get(reverse('library-shelf-list')).status_code, 403)
        self.assertEqual(member_client.get(reverse('library-book-list')).status_code, 403)
        self.assertEqual(member_client.get(reverse('library-loan-list')).status_code, 403)
        self.assertEqual(member_client.get(reverse('library-public-link')).status_code, 403)

        pastor_client = self.client_for(self.pastor)
        self.assertEqual(pastor_client.get(reverse('library-book-list')).status_code, 200)

    def test_lider_role_is_assignable_by_authorized_roles(self):
        for role in (
            ChurchMembership.Role.PASTOR,
            ChurchMembership.Role.ADMIN_TECNICO,
        ):
            actor = make_user_with_membership(
                f'actor-{role}@roles.test', self.church, role,
            )
            from accounts.services import assignable_roles

            self.assertIn(ChurchMembership.Role.LIDER, assignable_roles(actor, self.church))

    def test_library_alerts_reach_lider_not_tesoureiro(self):
        book = self.make_book(self.church, title='Livro com Prazo')
        self.make_loan(
            self.church, book,
            borrowed_at=timezone.localdate(),
            expected_return=timezone.localdate() + timedelta(days=2),
        )
        response = self.client_for(self.lider).get(reverse('alerts'))
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'library_loan_return_soon',
            {alert['type'] for alert in response.data['alerts']},
        )

        treasurer = make_user_with_membership(
            'tesoureiro@roles.test', self.church,
            ChurchMembership.Role.TESOUREIRO,
        )
        response = self.client_for(treasurer).get(reverse('alerts'))
        self.assertNotIn(
            'library_loan_return_soon',
            {alert['type'] for alert in response.data['alerts']},
        )

    def test_permission_catalog_includes_library_codes_for_lider(self):
        from accounts.permission_catalog import default_for_role

        self.assertTrue(default_for_role('library.view', 'LIDER'))
        self.assertTrue(default_for_role('library.manage', 'LIDER'))
        self.assertFalse(default_for_role('library.manage', 'MEMBRO'))


class SeedLibraryDemoCommandTests(TestCase):
    def setUp(self):
        self.church = make_church('Igreja Seed Biblioteca')

    @override_settings(DEBUG=True)
    def test_seed_creates_demo_catalog_and_is_idempotent(self):
        output = StringIO()
        call_command(
            'seed_library_demo',
            church_id=self.church.pk,
            stdout=output,
        )
        self.assertEqual(Shelf.objects.filter(church=self.church).count(), 4)
        self.assertEqual(Book.objects.filter(church=self.church).count(), 120)
        self.assertEqual(
            BookLoan.objects.filter(
                church=self.church,
                notes='[seed_library_demo loan]',
            ).count(),
            24,
        )

        call_command(
            'seed_library_demo',
            church_id=self.church.pk,
            stdout=StringIO(),
        )
        self.assertEqual(Shelf.objects.filter(church=self.church).count(), 4)
        self.assertEqual(Book.objects.filter(church=self.church).count(), 120)
        self.assertEqual(
            BookLoan.objects.filter(
                church=self.church,
                notes='[seed_library_demo loan]',
            ).count(),
            24,
        )

    @override_settings(DEBUG=False)
    def test_seed_refuses_non_debug_environment(self):
        with self.assertRaises(CommandError):
            call_command(
                'seed_library_demo',
                church_id=self.church.pk,
                stdout=StringIO(),
            )
        self.assertFalse(Book.objects.filter(church=self.church).exists())
