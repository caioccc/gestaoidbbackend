import re
import secrets
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from core.storage import church_upload_to, media_storage


def normalize_isbn(value):
    digits = re.sub(r'[^0-9Xx]', '', (value or '').strip()).upper()
    if len(digits) == 10:
        total = 0
        for index, char in enumerate(digits[:9]):
            total += int(char) * (10 - index)
        total += (10 if digits[9] == 'X' else int(digits[9]))
        if total % 11:
            raise ValidationError({'isbn': ['ISBN-10 inválido.']})
        return digits
    if len(digits) == 13:
        if not digits.isdigit():
            raise ValidationError({'isbn': ['ISBN-13 inválido.']})
        total = sum(
            int(char) * (1 if index % 2 == 0 else 3)
            for index, char in enumerate(digits)
        )
        if total % 10:
            raise ValidationError({'isbn': ['ISBN-13 inválido.']})
        return digits
    raise ValidationError({'isbn': ['Informe um ISBN-10 ou ISBN-13 válido.']})


def format_isbn(value):
    digits = re.sub(r'[^0-9Xx]', '', (value or '').strip()).upper()
    if len(digits) == 10:
        return f'{digits[0]}-{digits[1:4]}-{digits[4:9]}-{digits[9]}'
    if len(digits) == 13:
        return f'{digits[:3]}-{digits[3]}-{digits[4:7]}-{digits[7:12]}-{digits[12]}'
    return digits


def natural_sort_key(value):
    chunks = []
    for part in re.split(r'(\d+)', value or ''):
        if not part:
            continue
        if part.isdigit():
            chunks.append((1, str(int(part)).zfill(12)))
        else:
            chunks.append((0, part.casefold()))
    return tuple(chunks)


class Shelf(models.Model):
    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='library_shelves',
        verbose_name='Igreja',
    )
    code = models.CharField('Código', max_length=32)
    name = models.CharField('Nome', max_length=120)
    room = models.CharField('Sala', max_length=120, blank=True)
    bookcase = models.CharField('Estante', max_length=120, blank=True)
    shelf = models.CharField('Prateleira', max_length=32, blank=True)
    notes = models.TextField('Observações', blank=True)
    is_active = models.BooleanField('Ativa', default=True)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Estante da Biblioteca'
        verbose_name_plural = 'Estantes da Biblioteca'
        ordering = ['room', 'bookcase', 'shelf', 'code']
        constraints = [
            models.UniqueConstraint(
                models.functions.Lower('code'),
                'church',
                name='library_shelf_unique_church_code',
            ),
        ]

    def __str__(self):
        return f'{self.code} — {self.name}'

    @property
    def label(self):
        parts = [self.room, self.bookcase, self.shelf, self.code]
        return ' · '.join(str(part).strip() for part in parts if part and str(part).strip())


class Book(models.Model):
    class Condition(models.TextChoices):
        NEW = 'NEW', 'Novo'
        GOOD = 'GOOD', 'Bom'
        DAMAGED = 'DAMAGED', 'Danificado'
        LOST = 'LOST', 'Perdido'
        DISCARDED = 'DISCARDED', 'Descartado'

    UNAVAILABLE_CONDITIONS = (Condition.LOST, Condition.DISCARDED)

    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='library_books',
        verbose_name='Igreja',
    )
    title = models.CharField('Título', max_length=255)
    subtitle = models.CharField('Subtítulo', max_length=255, blank=True)
    authors = models.TextField('Autores', blank=True)
    isbn = models.CharField('ISBN', max_length=17, blank=True)
    copy_code = models.CharField('Código da cópia', max_length=32)
    publisher = models.CharField('Editora', max_length=150, blank=True)
    edition = models.CharField('Edição', max_length=50, blank=True)
    publication_year = models.PositiveIntegerField('Ano de publicação', null=True, blank=True)
    language = models.CharField('Idioma', max_length=50, blank=True)
    subject = models.CharField('Assunto', max_length=150, blank=True)
    pages = models.PositiveIntegerField('Páginas', null=True, blank=True)
    acquired_at = models.DateField('Data de aquisição', null=True, blank=True)
    acquisition_source = models.CharField('Origem da aquisição', max_length=150, blank=True)
    value = models.DecimalField(
        'Valor', max_digits=12, decimal_places=2,
        null=True, blank=True,
    )
    condition = models.CharField(
        'Estado', max_length=20, choices=Condition.choices,
        default=Condition.GOOD,
    )
    notes = models.TextField('Observações', blank=True)
    cover = models.ImageField(
        'Capa',
        storage=media_storage,
        upload_to=church_upload_to('library/covers'),
        max_length=255,
        null=True,
        blank=True,
    )
    classification = models.CharField('CDD', max_length=20, blank=True)
    cutter = models.CharField('Cutter', max_length=20, blank=True)
    call_number = models.CharField('Cota', max_length=50, blank=True)
    shelf = models.ForeignKey(
        Shelf,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='books',
        verbose_name='Estante',
    )
    shelf_position = models.PositiveIntegerField('Posição na estante', default=0)
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Livro'
        verbose_name_plural = 'Livros'
        ordering = ['call_number', 'title', 'copy_code']
        constraints = [
            models.UniqueConstraint(
                models.functions.Lower('copy_code'),
                'church',
                name='library_book_unique_church_copy_code',
            ),
        ]
        indexes = [
            models.Index(
                fields=['church', 'shelf', 'shelf_position'],
                name='library_book_church_shelf_idx',
            ),
        ]

    def __str__(self):
        return f'{self.title} ({self.copy_code})'

    def save(self, *args, **kwargs):
        self.call_number = f'{self.classification or ""} {self.cutter or ""}'.strip()
        super().save(*args, **kwargs)

    @property
    def isbn_display(self):
        return format_isbn(self.isbn)

    @property
    def availability(self):
        if self.condition in self.UNAVAILABLE_CONDITIONS:
            return 'unavailable'
        if self.current_open_loan() is not None:
            return 'loaned'
        return 'available'

    @property
    def shelf_label(self):
        return self.shelf.label if self.shelf_id else 'Sem estante'

    @property
    def natural_sort_key(self):
        return natural_sort_key(f'{self.call_number} {self.title}'.strip())

    def current_open_loan(self):
        cached = getattr(self, 'open_loans_cache', None)
        if cached is not None:
            return cached[0] if cached else None
        return (
            self.loans.filter(returned_at__isnull=True)
            .order_by('-borrowed_at', '-id')
            .first()
        )


class BookLoan(models.Model):
    church = models.ForeignKey(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='library_loans',
        verbose_name='Igreja',
    )
    book = models.ForeignKey(
        Book,
        on_delete=models.CASCADE,
        related_name='loans',
        verbose_name='Livro',
    )
    member = models.ForeignKey(
        'accounts.Member',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='library_loans',
        verbose_name='Membro',
    )
    borrower_name = models.CharField('Nome do tomador', max_length=200, blank=True)
    borrower_phone = models.CharField('Telefone do tomador', max_length=25, blank=True)
    borrowed_at = models.DateField('Data do empréstimo')
    expected_return = models.DateField('Devolução prevista')
    returned_at = models.DateTimeField('Devolvido em', null=True, blank=True)
    notes = models.TextField('Observações', blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Registrado por',
    )
    returned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Baixa dada por',
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Empréstimo de Livro'
        verbose_name_plural = 'Empréstimos de Livros'
        ordering = ['-borrowed_at', '-id']
        indexes = [
            models.Index(
                fields=['church', 'returned_at', 'expected_return'],
                name='library_loan_church_open_idx',
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['book'],
                condition=models.Q(returned_at__isnull=True),
                name='library_one_open_loan_per_book',
            ),
        ]

    def __str__(self):
        return f'{self.book} → {self.borrower_display}'

    @property
    def borrower_display(self):
        if self.member_id:
            return self.member.name
        return self.borrower_name or '—'

    @property
    def contact_phone(self):
        if self.member_id:
            return (self.member.phone or '').strip()
        return (self.borrower_phone or '').strip()

    @property
    def whatsapp_url(self):
        phone = self.contact_phone
        if not phone:
            return None
        digits = re.sub(r'\D', '', phone)
        if len(digits) in (10, 11):
            digits = f'55{digits}'
        if len(digits) < 12 or len(digits) > 15:
            return None
        message = 'Olá! Falamos da igreja sobre o livro emprestado.'
        return f'https://wa.me/{digits}?text={quote(message)}'

    def status_on(self, on=None):
        if self.returned_at is not None:
            return 'returned'
        today = on or timezone.localdate()
        if self.expected_return < today:
            return 'overdue'
        return 'active'


class LibrarySettings(models.Model):
    church = models.OneToOneField(
        'accounts.Church',
        on_delete=models.CASCADE,
        related_name='library_settings',
        verbose_name='Igreja',
    )
    public_hash = models.CharField(
        'Hash público', max_length=64, unique=True, blank=True,
    )
    created_at = models.DateTimeField('Criado em', auto_now_add=True)
    updated_at = models.DateTimeField('Atualizado em', auto_now=True)

    class Meta:
        verbose_name = 'Configuração da Biblioteca'
        verbose_name_plural = 'Configurações da Biblioteca'

    def __str__(self):
        return f'Biblioteca de {self.church.name}'

    def ensure_public_hash(self):
        if not self.public_hash:
            self.public_hash = secrets.token_urlsafe(32)
        return self.public_hash

    def save(self, *args, **kwargs):
        self.ensure_public_hash()
        super().save(*args, **kwargs)
