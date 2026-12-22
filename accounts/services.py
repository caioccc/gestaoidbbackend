"""Serviços de notificação por e-mail do app accounts.

Centraliza o envio de e-mails transacionais: credenciais no cadastro,
e notificações de aprovação/rejeição de congregações.
"""
import base64
import hashlib
import logging
import re
import time
import unicodedata

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import EmailMultiAlternatives
from django.db import transaction as db_transaction
from django.template.loader import render_to_string
from django.utils import timezone
from urllib.parse import unquote


PUBLIC_MEMBER_EDIT_FIELDS = (
    'name', 'phone', 'email', 'birth_date', 'baptism_date', 'cpf', 'rg',
    'born_in_city', 'born_in_state', 'profession', 'education_level',
    'marital_status', 'marriage_date', 'father_name', 'mother_name',
    'church_entry', 'church_entry_other', 'street', 'number', 'complement',
    'neighborhood', 'city', 'state', 'cep', 'latitude', 'longitude',
    'location_source', 'notes', 'photo', 'relatives',
)

PIX_KEY_TYPES = ('CNPJ', 'CPF', 'Telefone', 'E-mail', 'Chave Aleatória')


def normalize_pix_key(key, pix_type):
    value = str(key or '').strip()
    if pix_type == 'CPF':
        return re.sub(r'\D', '', value)
    if pix_type == 'CNPJ':
        return re.sub(r'[^0-9A-Za-z]', '', value).upper()
    if pix_type == 'Telefone':
        digits = re.sub(r'\D', '', value)
        if len(digits) == 12 and digits.startswith('55'):
            return f'+55{digits[2:]}'
        if len(digits) in (10, 11):
            return f'+55{digits}'
        return f'+{digits}'
    return value


def validate_pix_key(key, pix_type):
    value = str(key or '').strip()
    if not value:
        return 'Informe a chave PIX para este link.'
    if pix_type not in PIX_KEY_TYPES:
        return 'Selecione um tipo de chave PIX válido.'

    valid = False
    if pix_type == 'CPF':
        valid = len(re.sub(r'\D', '', value)) == 11
    elif pix_type == 'CNPJ':
        normalized = re.sub(r'[^0-9A-Za-z]', '', value)
        valid = len(normalized) == 14 and normalized.isalnum()
    elif pix_type == 'Telefone':
        digits = re.sub(r'\D', '', value)
        valid = len(digits) in (10, 11) or (
            digits.startswith('55') and len(digits) in (12, 13)
        )
    elif pix_type == 'E-mail':
        valid = len(value) <= 77 and bool(
            re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value)
        )
    elif pix_type == 'Chave Aleatória':
        valid = bool(re.fullmatch(
            r'(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32})',
            value,
            re.IGNORECASE,
        ))

    if not valid:
        return f'Chave PIX inválida para o tipo {pix_type}.'
    if len(normalize_pix_key(value, pix_type)) > 77:
        return 'A chave PIX deve ter no máximo 77 caracteres.'
    return None


def next_member_card_number(church) -> str:
    """Próxima matrícula sequencial por igreja (ex.: '0007'), sem prefixo.

    Baseia-se no maior número já atribuído para não colidir após exclusões.
    """
    from django.db import models
    from django.db.models.functions import Cast

    from .models import Member

    latest = (
        Member.objects.filter(church=church)
        .exclude(card_number__isnull=True)
        .filter(card_number__regex=r'^\d{1,10}$')
        .annotate(num=Cast('card_number', output_field=models.IntegerField()))
        .order_by('-num')
        .values_list('num', flat=True)
        .first()
    )
    return f'{(latest or 0) + 1:04d}'


logger = logging.getLogger(__name__)

APP_NAME = 'Gestão IDB'
APP_TAGLINE = 'Sistema Integrado de Gestão Eclesial das Igrejas de Deus no Brasil'


def _send_template_email(to_email, subject, html_template, context):
    """Envia e-mail HTML + texto com template, sem quebrar o fluxo em erro."""
    base_ctx = {
        'app_name': APP_NAME,
        'app_tagline': APP_TAGLINE,
        'frontend_url': settings.FRONTEND_URL,
    }
    base_ctx.update(context)

    try:
        html = render_to_string(html_template, base_ctx)
        msg = EmailMultiAlternatives(
            subject=subject,
            body=html,
            from_email=settings.DEFAULT_FROM_EMAIL or settings.EMAIL_HOST_USER,
            to=[to_email],
        )
        msg.attach_alternative(html, 'text/html')
        msg.send(fail_silently=False)
        logger.info('E-mail enviado para %s (assunto: %s)', to_email, subject)
    except Exception:  # noqa: BLE001 — nunca derruba o fluxo principal
        logger.exception('Falha ao enviar e-mail para %s (%s)', to_email, subject)


def send_registration_credentials(email, password, church_name, account_name):
    """Envia email + senha no momento do cadastro da congregação.

    A senha existe em texto puro apenas durante a request de cadastro
    (o banco guarda somente o hash). Por isso ela é enviada aqui.
    """
    _send_template_email(
        email,
        f'Credenciais de acesso — {APP_NAME}',
        'accounts/emails/registration_credentials.html',
        {
            'email': email,
            'password': password,
            'church_name': church_name,
            'account_name': account_name,
        },
    )


def send_approval_notification(email, church_name, account_name):
    """Notifica que a congregação foi aprovada e o acesso está ativo."""
    _send_template_email(
        email,
        f'Igreja aprovada — {APP_NAME}',
        'accounts/emails/approval.html',
        {
            'email': email,
            'church_name': church_name,
            'account_name': account_name,
            'status': 'approved',
        },
    )


def send_rejection_notification(email, church_name, account_name):
    """Notifica que a congregação foi rejeitada."""
    _send_template_email(
        email,
        f'Cadastro não aprovado — {APP_NAME}',
        'accounts/emails/rejection.html',
        {
            'email': email,
            'church_name': church_name,
            'account_name': account_name,
            'status': 'rejected',
        },
    )


def send_password_reset(email, password, church_name, account_name):
    """Envia a nova senha do login responsável (após reset)."""
    _send_template_email(
        email,
        f'Senha alterada — {APP_NAME}',
        'accounts/emails/password_reset.html',
        {
            'email': email,
            'password': password,
            'church_name': church_name,
            'account_name': account_name,
        },
    )


def normalize_accounting_category(raw) -> str:
    """Normaliza a chave de uma categoria contábil para uso/consulta.

    Ex.: 'Congregação ABC' -> 'CONGREGACAO_ABC'; 'sede/centro' -> 'SEDE_CENTRO'.
    Remove acentos, espaços, barras e hífens (trocados por underscore).
    """
    import unicodedata

    if not raw:
        return ''
    text = unicodedata.normalize('NFKD', str(raw))
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = text.upper()
    text = text.replace(' ', '_').replace('/', '_').replace('-', '_')
    text = re.sub(r'[^A-Z0-9_]+', '_', text)
    text = re.sub(r'_+', '_', text).strip('_')
    return text


def persist_accounting_category(raw) -> str:
    """Garante categoria contábil válida, persistindo a personalizada no catálogo.

    Categorias padrão (DepartmentCategory) não geram registro. Categorias novas
    (ex.: CONGREGACAO_ABC) são gravadas na tabela `AccountingCategory` para uso
    futuro. Retorna a chave normalizada (ou '' se vazia/inválida).
    """
    from finance.models import DepartmentCategory

    from .models import AccountingCategory

    key = normalize_accounting_category(raw)
    if not key:
        return ''
    if key in DepartmentCategory.values:
        return key
    AccountingCategory.objects.get_or_create(
        key=key,
        defaults={'label': str(raw).strip()},
    )
    return key


def create_church_user(church, email, name, role):
    """Cria/vincula o primeiro usuário responsável de uma congregação.

    Reutilizado pela criação direta da Sede. Se o usuário ainda não existe,
    gera uma senha aleatória, cria a conta ativa e envia as credenciais.
    """
    from django.utils.crypto import get_random_string

    from .models import ChurchMembership, User as UserModel

    email = (email or '').strip().lower()
    user = UserModel.objects.filter(email__iexact=email).first()
    if user is None:
        password = get_random_string(length=10)
        user = UserModel.objects.create_user(
            email=email,
            password=password,
            name=(name or '').strip(),
            is_active=True,
        )
        send_registration_credentials(
            email=email,
            password=password,
            church_name=church.name,
            account_name=user.name,
        )
    membership, _created = ChurchMembership.objects.get_or_create(
        user=user,
        church=church,
        defaults={'role': role},
    )
    if not _created and membership.role != role:
        membership.role = role
        membership.save(update_fields=['role'])
    if user.church_id is None:
        user.church = church
        user.is_active = True
        user.save(update_fields=['church', 'is_active'])
    return user, membership


def link_church_user(church, user, role):
    """Vincula um usuário já cadastrado como responsável de uma congregação.

    Usado no fluxo "responsável = usuário existente": cria (ou atualiza) o
    vínculo ChurchMembership e aponta User.church quando o usuário ainda não
    tem igreja ativa — sem criar conta nova nem enviar credenciais.
    """
    from .models import ChurchMembership

    membership, _created = ChurchMembership.objects.get_or_create(
        user=user,
        church=church,
        defaults={'role': role},
    )
    if not _created and membership.role != role:
        membership.role = role
        membership.save(update_fields=['role'])
    if user.church_id is None:
        user.church = church
        user.is_active = True
        user.save(update_fields=['church', 'is_active'])
    return user, membership


def data_url_to_file(data_url, name):
    """Converte um data URL (ex.: data:image/png;base64,...) em UploadedFile.

    Usa SimpleUploadedFile para que um CloudinaryField.pre_save reconheça o
    valor e envie a imagem ao Cloudinary durante o save() do modelo.
    """
    if not data_url or ',' not in data_url:
        return None
    try:
        header, b64 = data_url.split(',', 1)
        content = base64.b64decode(b64)
    except (ValueError, TypeError, base64.binascii.Error):
        return None
    if not content:
        return None
    content_type = (
        header.split(';')[0].replace('data:', '') if 'data:' in header else 'image/png'
    )
    return SimpleUploadedFile(name, content, content_type=content_type)


def normalize_person_name(value) -> str:
    import unicodedata  # noqa: PLC0415

    normalized = unicodedata.normalize('NFKD', str(value or ''))
    normalized = ''.join(c for c in normalized if not unicodedata.combining(c))
    return ' '.join(normalized.casefold().split())


def find_member_for_relative(church, name, birth_date, exclude_member_id=None):
    """Encontra um membro da igreja pelo nome normalizado + data de nascimento."""
    from .models import Member  # noqa: PLC0415

    if church is None or not name or not birth_date:
        return None
    target = normalize_person_name(name)
    if not target:
        return None
    candidates = Member.objects.filter(
        church=church,
        status=Member.Status.ACTIVE,
        is_sentinel=False,
        birth_date=birth_date,
    ).only('id', 'name', 'birth_date', 'phone', 'church_id', 'status')
    if exclude_member_id:
        candidates = candidates.exclude(pk=exclude_member_id)
    for candidate in candidates:
        if normalize_person_name(candidate.name) == target:
            return candidate
    return None


RECIPROCAL_KINSHIP = {
    'CONJUGE': 'CONJUGE',
    'IRMAO': 'IRMAO',
    'AVO': 'NETO',
    'NETO': 'AVO',
    'PAI': 'FILHO',
    'MAE': 'FILHO',
    'OUTRO': 'OUTRO',
}

PARENT_KINSHIPS = ('PAI', 'MAE')


def reciprocal_kinship_for(kinship, explicit=None, existing=None):
    """Resolve o parentesco do lado espelhado.

    `FILHO` é ambíguo sem campo de sexo/gênero: usa a escolha explícita da
    secretaria ou, em edição, o parentesco já gravado no lado espelhado.
    """
    if kinship == 'FILHO':
        if explicit in PARENT_KINSHIPS:
            return explicit
        if existing in PARENT_KINSHIPS:
            return existing
        raise ValueError(
            'Informe se o membro é pai ou mãe no vínculo recíproco.'
        )
    reciprocal = RECIPROCAL_KINSHIP.get(kinship)
    if not reciprocal:
        raise ValueError('Grau de parentesco inválido para o vínculo recíproco.')
    return reciprocal


def _ensure_relative_pair_is_valid(member, linked_member):
    """Valida as invariantes de igreja, self e sentinela do vínculo."""
    from .models import Member  # noqa: PLC0415

    if member is None or linked_member is None:
        return
    if member.pk == linked_member.pk:
        raise ValueError('Um membro não pode ser parente de si mesmo.')
    if linked_member.is_sentinel:
        raise ValueError('O membro vinculado não pode ser o registro sentinela.')
    if member.church_id != linked_member.church_id:
        raise ValueError('O membro vinculado precisa ser da mesma igreja.')


def sync_reciprocal_relative(relative, reciprocal=None):
    """Cria ou atualiza a relação espelhada no membro vinculado.

    A linha espelhada usa sempre os dados cadastrais atuais do membro dono,
    mantendo nome, nascimento e telefone consistentes nos dois lados.
    """
    from .models import MemberRelative  # noqa: PLC0415

    linked_member = relative.linked_member
    if linked_member is None:
        return None
    member = relative.member
    _ensure_relative_pair_is_valid(member, linked_member)

    counterparts = MemberRelative.objects.filter(
        member_id=linked_member.pk,
        linked_member_id=member.pk,
    ).order_by('id')
    counterpart = counterparts.first()
    kinship = reciprocal_kinship_for(
        relative.kinship,
        explicit=reciprocal,
        existing=counterpart.kinship if counterpart else None,
    )
    values = {
        'name': member.name,
        'birth_date': member.birth_date,
        'phone': member.phone,
        'kinship': kinship,
    }
    if counterpart is None:
        return MemberRelative.objects.create(
            member_id=linked_member.pk,
            linked_member_id=member.pk,
            **values,
        )
    for field, value in values.items():
        setattr(counterpart, field, value)
    counterpart.save(update_fields=list(values))
    # Remove duplicatas antigas do mesmo par, se existirem.
    counterparts.exclude(pk=counterpart.pk).delete()
    return counterpart


def remove_reciprocal_relations(member_id, linked_member_id):
    """Remove do membro vinculado qualquer relação que aponte para o membro."""
    from .models import MemberRelative  # noqa: PLC0415

    if member_id is None or linked_member_id is None:
        return 0
    deleted, _ = MemberRelative.objects.filter(
        member_id=linked_member_id,
        linked_member_id=member_id,
    ).delete()
    return deleted


def sync_linked_relative_fields(member):
    """Propaga nome, nascimento e telefone atuais aos parentes vinculados."""
    from .models import MemberRelative  # noqa: PLC0415

    if member is None or member.pk is None:
        return 0
    return MemberRelative.objects.filter(linked_member=member).update(
        name=member.name,
        birth_date=member.birth_date,
        phone=member.phone,
    )


def cloudinary_url(field):
    """Resolve a URL acessível de um CloudinaryField (ou None)."""
    if not field:
        return None
    try:
        return getattr(field, 'url', None) or (field.name if field.name else None)
    except Exception:  # noqa: BLE001
        return field.name if getattr(field, 'name', None) else None


def apply_public_member_data(member, data, clear_photo_when_empty=False):
    """Aplica ao membro os campos validados do formulário público."""
    from .models import Member, MemberRelative

    values = dict(data)
    for date_field in ('birth_date', 'baptism_date', 'marriage_date'):
        if values.get(date_field) in (None, ''):
            values[date_field] = None
    photo_raw = values.pop('photo', '') or ''
    relatives = values.pop('relatives', None) or []
    if not isinstance(relatives, list):
        relatives = []

    photo_file = data_url_to_file(photo_raw, 'member_photo.png')
    if photo_file is not None:
        member.photo = photo_file
    elif clear_photo_when_empty and not photo_raw:
        member.photo = None

    for field in PUBLIC_MEMBER_EDIT_FIELDS:
        if field in values and field not in (
            'name', 'photo', 'relatives', 'latitude', 'longitude',
            'location_source',
        ):
            setattr(member, field, values[field])
    if values.get('name'):
        member.name = values['name'].strip()
    coords = valid_member_coordinates(
        values.get('latitude'), values.get('longitude')
    )
    if coords:
        member.latitude, member.longitude = coords
        source = values.get('location_source')
        if source in Member.LocationSource.values:
            member.location_source = source
        else:
            member.location_source = Member.LocationSource.GEOCODED
        member.geocode_status = Member.GeocodeStatus.FOUND
        member.geocoded_at = timezone.now()
    member.save()
    if not coords:
        geocode_member_and_save(member)

    previous_links = list(
        MemberRelative.objects.filter(member=member)
        .exclude(linked_member__isnull=True)
        .values_list('linked_member_id', flat=True)
    )
    with db_transaction.atomic():
        member.relatives.all().delete()
        for linked_member_id in previous_links:
            remove_reciprocal_relations(member.id, linked_member_id)
        for rel in relatives:
            name = (rel.get('name') or '').strip()
            birth_date = rel.get('birth_date') or None
            created = MemberRelative.objects.create(
                member=member,
                name=name,
                kinship=rel.get('kinship'),
                birth_date=birth_date,
                phone=(rel.get('phone') or '').strip(),
                linked_member=find_member_for_relative(
                    member.church,
                    name,
                    birth_date,
                    exclude_member_id=member.id,
                ),
            )
            if created.linked_member_id:
                try:
                    sync_reciprocal_relative(created)
                except ValueError:
                    # FILHO sem escolha explícita: mantém o vínculo para foto,
                    # mas não cria a relação recíproca ambígua.
                    pass
    return member


def normalize_qr_code(value):
    text = unquote(str(value or '').strip())
    if not text:
        return ''
    text = text.split('?', 1)[0].rstrip('/')
    if '/' in text:
        text = text.split('/')[-1]
    return text.replace(' ', '').upper()


_PUBLIC_NAME_PARTICLES = frozenset({'de', 'da', 'do', 'das', 'dos', 'e'})
_PUBLIC_NAME_SUFFIXES = frozenset({'junior', 'filho', 'neto', 'neta'})


def _fold_name_token(token):
    """Compara partículas/sufixos sem acento e sem diferenciar maiúsculas."""
    decomposed = unicodedata.normalize('NFKD', token)
    return ''.join(
        char for char in decomposed if not unicodedata.combining(char)
    ).lower()


def format_public_display_name(name):
    """Retorna primeiro nome + inicial do último sobrenome.

    A regra nunca devolve o nome completo: partículas (de/da/do/das/dos/e)
    não contam como sobrenome e sufixos (Júnior/Filho/Neto/Neta) só são
    usados quando não há sobrenome anterior. Nome de um único token é
    devolvido inteiro; nome vazio devolve string vazia.
    """
    tokens = str(name or '').split()
    if not tokens:
        return ''

    meaningful = [
        token for token in tokens
        if _fold_name_token(token) not in _PUBLIC_NAME_PARTICLES
    ]
    if not meaningful:
        return ''

    first_name = meaningful[0]
    if len(meaningful) == 1:
        return first_name

    surnames = meaningful[1:]
    surname = surnames[-1]
    if _fold_name_token(surname) in _PUBLIC_NAME_SUFFIXES and len(surnames) > 1:
        for candidate in reversed(surnames[:-1]):
            if _fold_name_token(candidate) not in _PUBLIC_NAME_SUFFIXES:
                surname = candidate
                break
        else:
            surname = surnames[-2]

    return f'{first_name} {surname[0].upper()}.'


def resolve_qr_code(code, context=None):
    from .models import Member

    normalized = normalize_qr_code(code)
    if not normalized:
        return None
    member = (
        Member.objects.select_related('church')
        .filter(
            qr_hash=normalized,
            status=Member.Status.ACTIVE,
            church__status='ACTIVE',
            is_sentinel=False,
        )
        .first()
    )
    if member is None:
        return None
    return {
        'kind': 'member',
        'code': normalized,
        'member': member,
        'context': context,
        'url': f'{settings.FRONTEND_URL}/validar/{normalized}',
    }


# ---------------------------------------------------------------------------
# Importação do rol de membros (planilha xlsx/xls/csv)
# ---------------------------------------------------------------------------

EXPECTED_MEMBER_COLUMNS = [
    {'key': 'name', 'label': 'Nome', 'required': True,
     'aliases': ['nome', 'nome do membro', 'membro']},
    {'key': 'phone', 'label': 'Telefone', 'required': False,
     'aliases': ['telefone', 'telefone whatsapp', 'celular', 'whatsapp', 'contato']},
    {'key': 'email', 'label': 'E-mail', 'required': False,
     'aliases': ['e-mail', 'email', 'email do membro']},
    {'key': 'birth_date', 'label': 'Data de Nascimento', 'required': False,
     'aliases': ['nascimento', 'data de nascimento', 'data nascimento', 'nasc']},
    {'key': 'baptism_date', 'label': 'Data de Batismo', 'required': False,
     'aliases': ['batismo', 'data de batismo', 'data batismo']},
    {'key': 'cpf', 'label': 'CPF', 'required': False, 'aliases': ['cpf']},
    {'key': 'rg', 'label': 'RG', 'required': False, 'aliases': ['rg']},
    {'key': 'born_in_city', 'label': 'Naturalidade', 'required': False,
     'aliases': ['naturalidade', 'cidade de nascimento', 'cidade nascimento']},
    {'key': 'born_in_state', 'label': 'UF Nascimento', 'required': False,
     'aliases': ['uf', 'uf nascimento', 'estado nascimento']},
    {'key': 'profession', 'label': 'Profissão', 'required': False,
     'aliases': ['profissao', 'profissão', 'ocupacao', 'ocupação']},
    {'key': 'education_level', 'label': 'Escolaridade', 'required': False,
     'aliases': ['escolaridade']},
    {'key': 'marital_status', 'label': 'Estado Civil', 'required': False,
     'aliases': ['estado civil']},
    {'key': 'marriage_date', 'label': 'Data de Casamento', 'required': False,
     'aliases': ['casamento', 'data de casamento', 'data casamento']},
    {'key': 'father_name', 'label': 'Nome do Pai', 'required': False,
     'aliases': ['nome do pai', 'pai']},
    {'key': 'mother_name', 'label': 'Nome da Mãe', 'required': False,
     'aliases': ['nome da mae', 'nome da mãe', 'mae', 'mãe']},
    {'key': 'church_entry', 'label': 'Forma de Entrada', 'required': False,
     'aliases': ['forma de entrada', 'entrada']},
    {'key': 'status', 'label': 'Status', 'required': False,
     'aliases': ['status', 'situacao', 'situação']},
    {'key': 'street', 'label': 'Rua / Avenida', 'required': False,
     'aliases': ['rua', 'avenida', 'logradouro', 'endereco', 'endereço']},
    {'key': 'number', 'label': 'Número', 'required': False,
     'aliases': ['numero', 'número', 'nº', 'no']},
    {'key': 'complement', 'label': 'Complemento', 'required': False,
     'aliases': ['complemento', 'complement', 'apto', 'bloco']},
    {'key': 'neighborhood', 'label': 'Bairro', 'required': False,
     'aliases': ['bairro']},
    {'key': 'city', 'label': 'Cidade', 'required': False,
     'aliases': ['cidade', 'municipio', 'município']},
    {'key': 'state', 'label': 'UF', 'required': False,
     'aliases': ['uf', 'estado', 'estado (uf)']},
    {'key': 'cep', 'label': 'CEP', 'required': False,
     'aliases': ['cep']},
]

_MEMBER_MATCH_THRESHOLD = 0.65


def _csv_rows_from_text(text: str) -> list:
    """Lê linhas de um CSV escolhendo o delimitador mais frequente.

    Diferente do csv.Sniffer (que falha/erra quando há linhas com poucos
    campos, como ';;'), aqui contamos a ocorrência de cada delimitador nas
    linhas não-vazias e usamos o mais provável.
    """
    import csv  # noqa: PLC0415

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    nonempty_lines = [ln for ln in lines if len([c for c in ln if c in ',;\t|']) > 1]
    candidates = nonempty_lines or lines
    counts = {d: 0 for d in (',', ';', '\t', '|')}
    for ln in candidates:
        for d in counts:
            counts[d] += ln.count(d)
    delimiter = max(counts, key=counts.get) if any(counts.values()) else ','
    # A linha que separa apenas colunas pode ter o mesmo contagem; priorize ;
    # quando houver ';' (padrão brasileiro de exportação).
    if counts.get(';') and counts[';'] >= counts.get(',', 0):
        delimiter = ';'
    rows = list(csv.reader(text.splitlines(), delimiter=delimiter))
    return rows


def _read_member_headers(file) -> list:
    """Lê a linha de cabeçalho de xls/xlsx/csv (membros usam a linha 0)."""
    name = getattr(file, 'name', '') or ''
    ext = name.lower().rsplit('.', 1)[-1] if '.' in name else ''
    if ext == 'csv':
        import io  # noqa: PLC0415
        file.seek(0)
        data = file.read()
        file.seek(0)
        text = None
        for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                text = data.decode(enc)
                break
            except (UnicodeDecodeError, UnicodeEncodeError):
                continue
        if text is None:
            text = data.decode('utf-8', errors='replace')
        rows = _csv_rows_from_text(text)
        return rows[0] if rows else []
    try:
        import pandas as pd  # noqa: PLC0415
        df = pd.read_excel(file, header=None)
    except Exception:  # noqa: BLE001
        return []
    if df.shape[0] < 1:
        return []
    return ['' if pd.isna(v) else str(v).strip() for v in df.iloc[0].tolist()]


def _read_member_rows(file, n=3) -> list:
    """Lê as próximas `n` linhas de dados (após o cabeçalho)."""
    name = getattr(file, 'name', '') or ''
    ext = name.lower().rsplit('.', 1)[-1] if '.' in name else ''
    if ext == 'csv':
        import io  # noqa: PLC0415
        file.seek(0)
        data = file.read()
        file.seek(0)
        text = None
        for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                text = data.decode(enc)
                break
            except (UnicodeDecodeError, UnicodeEncodeError):
                continue
        if text is None:
            text = data.decode('utf-8', errors='replace')
        rows = _csv_rows_from_text(text)
        return [
            [str(c).strip() for c in row]
            for row in rows[1:1 + n]
        ]
    try:
        import pandas as pd  # noqa: PLC0415
        df = pd.read_excel(file, header=None)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for i in range(1, min(1 + n, df.shape[0])):
        out.append(['' if pd.isna(v) else str(v).strip() for v in df.iloc[i].tolist()])
    return out


def _norm_header(text: str) -> str:
    """Normaliza cabeçalho para casamento por similaridade."""
    import unicodedata  # noqa: PLC0415
    s = unicodedata.normalize('NFKD', str(text).strip().lower())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9 ]', ' ', s).strip()


def _best_member_match(item, headers, used):
    """Melhor cabeçalho real (não usado) para a coluna esperada."""
    from difflib import SequenceMatcher  # noqa: PLC0415
    best, best_name = _MEMBER_MATCH_THRESHOLD, None
    for h in headers:
        hn = _norm_header(h)
        if not hn or h in used:
            continue
        score = max(SequenceMatcher(None, hn, a).ratio() for a in item['aliases'])
        if score > best:
            best, best_name = score, h
    return best_name


def inspect_members_sheet(file) -> dict:
    """Lê a planilha do rol e devolve cabeçalhos + sugestão de mapeamento."""
    headers = _read_member_headers(file)
    used: set = set()
    suggested: dict = {}
    for item in EXPECTED_MEMBER_COLUMNS:
        match = _best_member_match(item, headers, used)
        if match is not None:
            suggested[item['key']] = match
            used.add(match)
    return {
        'kind': 'members',
        'headers': headers,
        'expected': EXPECTED_MEMBER_COLUMNS,
        'suggested': suggested,
        'rows': _read_member_rows(file),
    }


def _norm_value(raw) -> str:
    """Uppercase sem acentos e sem espaços duplicados (para enumerações)."""
    import unicodedata  # noqa: PLC0415
    s = unicodedata.normalize('NFKD', str(raw or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return re.sub(r'\s+', ' ', s).strip().upper()


def _parse_date(raw):
    """Converte dd/mm/aaaa ou aaaa-mm-dd em 'YYYY-MM-DD' (ou None)."""
    import datetime  # noqa: PLC0415
    from django.utils.dateparse import parse_date  # noqa: PLC0415

    raw = str(raw or '').strip()
    if not raw:
        return None
    value = parse_date(raw)
    if value is not None:
        return value.isoformat()
    for fmt in ('%d/%m/%Y', '%d-%m-%Y', '%d/%m/%y', '%d.%m.%Y'):
        try:
            return datetime.datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _canonical_cpf(raw) -> str:
    return re.sub(r'[^0-9]', '', str(raw or ''))


_MEMBER_ENUM_ALIASES = {
    'education_level': {
        'SEM_ESCOLARIDADE': {'SEM ESCOLARIDADE', 'NAO ALFABETIZADO', 'ANALFABETO'},
        'FUNDAMENTAL': {'FUNDAMENTAL', 'ENSINO FUNDAMENTAL', 'FUNDAMENTAL COMPLETO',
                        'ENSINO FUNDAMENTAL COMPLETO', 'PRIMARIO', '1 GRAU'},
        'MEDIO_INCOMPLETO': {'MEDIO INCOMPLETO', 'ENSINO MEDIO INCOMPLETO',
                             'SEGUNDO GRAU INCOMPLETO'},
        'MEDIO': {'MEDIO', 'MEDIO COMPLETO', 'ENSINO MEDIO', 'ENSINO MEDIO COMPLETO',
                  'SEGUNDO GRAU'},
        'SUPERIOR_INCOMPLETO': {'SUPERIOR INCOMPLETO', 'ENSINO SUPERIOR INCOMPLETO',
                                'FACULDADE INCOMPLETA'},
        'SUPERIOR': {'SUPERIOR', 'SUPERIOR COMPLETO', 'ENSINO SUPERIOR',
                     'ENSINO SUPERIOR COMPLETO', 'FACULDADE'},
        'POS_GRADUACAO': {'POS GRADUACAO', 'POS-GRADUACAO', 'MESTRADO', 'DOUTORADO',
                          'ESPECIALIZACAO'},
    },
    'marital_status': {
        'SOLTEIRO': {'SOLTEIRO', 'SOLTEIRA'},
        'CASADO': {'CASADO', 'CASADA'},
        'UNIAO_ESTAVEL': {'UNIAO ESTAVEL', 'UNIAO ESTAVEL CASADA'},
        'SEPARADO': {'SEPARADO', 'SEPARADA'},
        'DIVORCIADO': {'DIVORCIADO', 'DIVORCIADA'},
        'VIUVO': {'VIUVO', 'VIUVA'},
    },
    'church_entry': {
        'ACLAMACAO': {'ACLAMACAO', 'POR ACLAMACAO', 'ACLAMADO', 'ACLAMADA'},
        'BATISMO': {'BATISMO', 'BATIZADO', 'BATIZADA'},
        'RECONCILIACAO': {'RECONCILIACAO', 'RECONCILIADO', 'RECONCILIADA'},
        'TRANSFERENCIA': {'TRANSFERENCIA', 'CARTA DE TRANSFERENCIA', 'TRANSFERIDO',
                          'TRANSFERIDA'},
        'OUTRO': {'OUTRO', 'OUTRA'},
    },
    'status': {
        'ACTIVE': {'ATIVO', 'ATIVA', 'MEMBRO ATIVO'},
        'INACTIVE': {'INATIVO', 'INATIVA'},
    },
}


def _parse_enum(field, raw) -> str:
    """Normaliza um valor livre para o enum do membro (ou '' se não casa)."""
    norm = _norm_value(raw)
    if not norm:
        return ''
    for value, aliases in _MEMBER_ENUM_ALIASES[field].items():
        if norm in aliases or norm == value:
            return value
    return ''


def import_member_rows(church, file, mapping: dict, dry_run: bool = False) -> dict:
    """Importa o rol de membros a partir de uma planilha (xlsx/xls/csv).

    `mapping` casa {chave_esperada: cabeçalho_real}. Em dry_run nada é gravado;
    o resultado traz `imported`, `updated`, `errors` e `errors_by_row`.
    """
    from .models import Member

    headers = _read_member_headers(file)
    index: dict = {}
    for key, header in (mapping or {}).items():
        if header is None:
            continue
        try:
            index[key] = headers.index(header)
        except ValueError:
            index[key] = -1

    def cell(row, key):
        i = index.get(key)
        if i is None or i < 0 or i >= len(row):
            return ''
        return str(row[i]).strip()

    errors: list = []
    rows_by_line: dict = {}
    parsed_rows: list = []
    seen_cpfs: set = set()
    existing_cpfs: set = set(
        Member.objects.filter(church=church)
        .exclude(cpf='')
        .values_list('cpf', flat=True)
    )

    raw_rows = _all_member_rows(file)

    for lineno, row in enumerate(raw_rows, start=2):
        if all(not str(c).strip() for c in row):
            continue
        name = cell(row, 'name')
        if not name:
            errors.append(f'Linha {lineno}: nome é obrigatório.')
            continue
        cpf = _canonical_cpf(cell(row, 'cpf'))
        if cpf:
            if cpf in seen_cpfs or cpf in existing_cpfs:
                errors.append(f'Linha {lineno}: CPF {cpf} já cadastrado.')
                continue
            seen_cpfs.add(cpf)
        birth_date = _parse_date(cell(row, 'birth_date'))
        if cell(row, 'birth_date') and birth_date is None:
            errors.append(f'Linha {lineno}: data de nascimento inválida.')
            continue
        baptism_date = _parse_date(cell(row, 'baptism_date'))
        marriage_date = _parse_date(cell(row, 'marriage_date'))
        data = {
            'name': name[:150],
            'phone': cell(row, 'phone')[:20],
            'email': cell(row, 'email')[:254],
            'cpf': cpf[:14],
            'rg': cell(row, 'rg')[:20],
            'born_in_city': cell(row, 'born_in_city')[:100],
            'born_in_state': cell(row, 'born_in_state')[:2],
            'profession': cell(row, 'profession')[:100],
            'father_name': cell(row, 'father_name')[:150],
            'mother_name': cell(row, 'mother_name')[:150],
            'education_level': _parse_enum('education_level', cell(row, 'education_level')),
            'marital_status': _parse_enum('marital_status', cell(row, 'marital_status')),
            'church_entry': _parse_enum('church_entry', cell(row, 'church_entry')),
            'status': _parse_enum('status', cell(row, 'status')) or Member.Status.ACTIVE,
            'street': cell(row, 'street')[:150],
            'number': cell(row, 'number')[:20],
            'complement': cell(row, 'complement')[:100],
            'neighborhood': cell(row, 'neighborhood')[:100],
            'city': cell(row, 'city')[:100],
            'state': cell(row, 'state')[:2].upper().replace('.', ''),
            'cep': cell(row, 'cep')[:9],
        }
        if data['education_level'] == '' and cell(row, 'education_level'):
            errors.append(f'Linha {lineno}: escolaridade "{cell(row, "education_level")}" inválida.')
            continue
        if data['marital_status'] == '' and cell(row, 'marital_status'):
            errors.append(f'Linha {lineno}: estado civil "{cell(row, "marital_status")}" inválido.')
            continue
        if data['church_entry'] == '' and cell(row, 'church_entry'):
            errors.append(f'Linha {lineno}: forma de entrada "{cell(row, "church_entry")}" inválida.')
            continue
        data['birth_date'] = birth_date
        data['baptism_date'] = baptism_date
        data['marriage_date'] = marriage_date
        data['line'] = lineno
        parsed_rows.append(data)

    result = {
        'imported': 0,
        'updated': 0,
        'skipped': 0,
        'dry_run': dry_run,
        'errors': [f'[Rol de membros] {e}' for e in errors],
        'rows_by_line': rows_by_line,
    }
    if errors and not dry_run:
        result['skipped'] = len(parsed_rows)
        return result

    if not dry_run:
        created_members = []
        with db_transaction.atomic():
            for data in parsed_rows:
                line = data.pop('line')
                card = next_member_card_number(church)
                member = Member.objects.create(
                    church=church,
                    card_number=card,
                    **data,
                )
                created_members.append(member)
                rows_by_line[line] = ('created', member.id)
                result['imported'] += 1
        for member in created_members:
            geocode_member_and_save(member)
    else:
        for data in parsed_rows:
            line = data.pop('line')
            rows_by_line[line] = ('created', None)
            result['imported'] += 1

    return result


def _all_member_rows(file) -> list:
    """Lê todas as linhas de dados do arquivo (cabeçalho na linha 0)."""
    name = getattr(file, 'name', '') or ''
    ext = name.lower().rsplit('.', 1)[-1] if '.' in name else ''
    if ext == 'csv':
        import io  # noqa: PLC0415
        file.seek(0)
        data = file.read()
        file.seek(0)
        text = None
        for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                text = data.decode(enc)
                break
            except (UnicodeDecodeError, UnicodeEncodeError):
                continue
        if text is None:
            text = data.decode('utf-8', errors='replace')
        rows = _csv_rows_from_text(text)
        return rows[1:] if len(rows) > 1 else []
    try:
        import pandas as pd  # noqa: PLC0415
        df = pd.read_excel(file, header=None)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for i in range(1, df.shape[0]):
        out.append(['' if pd.isna(v) else str(v).strip() for v in df.iloc[i].tolist()])
    return out


# ---------------------------------------------------------------------------
# Alertas (polling) — aniversariantes e validade da carteirinha
# ---------------------------------------------------------------------------

ALERT_CARD_VALIDITY_WINDOW_DAYS = 30
ALERT_UPCOMING_DAYS = 8  # hoje + 7 dias; o dia atual é excluído do bloco "próximos"


def _month_day(date):
    """Par (mês, dia), tratando 29/02 como 28/02 em anos não bissextos."""
    if date.month == 2 and date.day == 29:
        return (2, 28)
    return (date.month, date.day)


SLA_VISITOR_GREEN_DAYS = 2
SLA_VISITOR_RED_DAYS = 6
SLA_VISITOR_STAGES = ('VISITOR', 'INTEGRATION')


def visitor_sla_state(days_waiting):
    """Classifica a espera de um visitante em verde / amarelo / vermelho.

    <= 48h verde, 2 a 5 dias amarelo, >= 6 dias vermelho. `days_waiting` é o
    número inteiro de dias desde a entrada na etapa. Retorna None para
    valores negativos (data futura, ex.: backfill importado).
    """
    if days_waiting is None or days_waiting < 0:
        return None
    if days_waiting >= SLA_VISITOR_RED_DAYS:
        return 'red'
    if days_waiting >= SLA_VISITOR_GREEN_DAYS:
        return 'yellow'
    return 'green'


def compute_visitor_alerts(church, today=None):
    """Alertas de SLA dos visitantes da igreja, já filtrados do sentinela.

    Dois tipos, ambos consumidos pelo sino e pelo painel da secretaria:
      - visitor_sla_critical: visitante esperando >= 6 dias;
      - visitor_unassigned: visitante sem responsável real, para redistribuição.

    O payload carrega `discipler_id` para que a view recorte a lista final
    conforme o papel de quem consulta.
    """
    from django.utils import timezone  # noqa: PLC0415

    from .models import Member  # noqa: PLC0415

    if today is None:
        today = timezone.localdate()

    visitors = (
        Member.objects.filter(church=church, lifecycle_stage__in=SLA_VISITOR_STAGES)
        .exclude(is_sentinel=True)
        .exclude(status=Member.Status.INACTIVE)
        .select_related('discipler')
        .order_by('name')
    )

    alerts = []
    for visitor in visitors:
        # Sem responsável real inclui tanto o sentinela quanto vínculo vazio.
        unassigned = visitor.discipler_id is None or visitor.discipler.is_sentinel
        if unassigned:
            alerts.append({
                'type': 'visitor_unassigned',
                'member_id': visitor.id,
                'member_name': visitor.name,
                'lifecycle_stage': visitor.lifecycle_stage,
                'waiting_days': visitor_waiting_days(visitor, today),
                'discipler_id': None,
                'discipler_name': '',
                'discipler_phone': '',
            })
            continue

        waiting = visitor_waiting_days(visitor, today)
        if visitor_sla_state(waiting) == 'red':
            alerts.append({
                'type': 'visitor_sla_critical',
                'member_id': visitor.id,
                'member_name': visitor.name,
                'lifecycle_stage': visitor.lifecycle_stage,
                'waiting_days': waiting,
                'discipler_id': visitor.discipler_id,
                'discipler_name': visitor.discipler.name,
                'discipler_phone': visitor.discipler.phone or '',
            })

    return alerts


def visitor_waiting_days(visitor, today=None):
    """Dias inteiros desde que o visitante entrou na etapa atual.

    Usa `stage_entered_at` quando disponível e cai para `created_at`, para que
    registros antigos sem o marcador continuem gerando sinal em vez de sumirem.
    """
    from django.utils import timezone  # noqa: PLC0415

    if today is None:
        today = timezone.localdate()
    reference = visitor.stage_entered_at or visitor.created_at
    if reference is None:
        return 0
    entered = timezone.localtime(reference).date() if timezone.is_aware(reference) else reference
    return max((today - entered).days, 0)


def compute_church_alerts(
    church, today=None, include_loans=False, visitor_scope=None,
    include_library_loans=False,
):
    """Alerta computado da igreja ativa: aniversários e validade da carteirinha.

    Devolve lista de dicionários (já serializáveis):
      - birthday_today / birthday_upcoming: um por membro;
      - card_validity_soon / card_validity_expired: um por igreja;
      - loan_return_today / loan_return_soon / loan_return_overdue: um por
        empréstimo aberto (somente quando `include_loans` é True);
      - visitor_sla_critical / visitor_unassigned: um por visitante em SLA
        crítico ou sem responsável (somente quando `visitor_scope` é True);
      - card_link_blocked: um por link de carteirinha bloqueado, sem repetir
        a cada tentativa; um link novo para o mesmo telefone resolve o alerta.

    `today` pode ser passado (date) para testes determinísticos.
    `visitor_scope` habilita os alertas de visitante: a secretaria precisa ver
    todos da igreja, enquanto o membro comum só vê os seus.
    """
    import datetime  # noqa: PLC0415
    from django.utils import timezone  # noqa: PLC0415

    from .card_links import mask_phone  # noqa: PLC0415
    from .models import CardAccessLink, Loan, Member

    if today is None:
        today = timezone.localdate()
    alerts = []

    members = (
        Member.objects.filter(church=church)
        .exclude(birth_date__isnull=True)
        .order_by('name')
    )

    upcoming_days = [today + datetime.timedelta(days=off) for off in range(ALERT_UPCOMING_DAYS)]
    upcoming_md = {_month_day(d) for d in upcoming_days}
    today_md = _month_day(today)
    upcoming_md.discard(today_md)

    for member in members:
        md = _month_day(member.birth_date)
        if md == today_md:
            alerts.append({
                'type': 'birthday_today',
                'member_id': member.id,
                'member_name': member.name,
                'date': today.isoformat(),
            })
        elif md in upcoming_md:
            match_date = next(
                (d for d in upcoming_days if _month_day(d) == md),
                today,
            )
            alerts.append({
                'type': 'birthday_upcoming',
                'member_id': member.id,
                'member_name': member.name,
                'date': match_date.isoformat(),
            })

    expiry = getattr(church, 'card_valid_until', None)
    if expiry is not None:
        if expiry < today:
            alerts.append({
                'type': 'card_validity_expired',
                'date': expiry.isoformat(),
            })
        elif expiry <= today + datetime.timedelta(days=ALERT_CARD_VALIDITY_WINDOW_DAYS):
            alerts.append({
                'type': 'card_validity_soon',
                'date': expiry.isoformat(),
            })

    # Um link bloqueado por tentativas gera um alerta simples. Um link novo
    # para o mesmo telefone resolve o alerta anterior (o mais recente manda).
    from .card_fields import CARD_CHURCH_KEYS  # noqa: PLC0415

    dirty_members = (
        Member.objects.filter(
            church=church,
            card_digital_needs_resend=True,
        )
        .order_by('name')
    )
    church_dirty = []
    member_dirty = []
    church_fields = set()
    for member in dirty_members:
        fields = list(member.card_digital_changed_fields or [])
        if 'legacy' in fields or any(
            field in CARD_CHURCH_KEYS for field in fields
        ):
            church_dirty.append(member)
            church_fields.update(
                field for field in fields if field in CARD_CHURCH_KEYS
            )
        else:
            member_dirty.append(member)
    if church_dirty:
        dates = [
            member.card_digital_needs_resend_at
            for member in church_dirty
            if member.card_digital_needs_resend_at
        ]
        alerts.append({
            'type': 'card_config_changed',
            'count': len(church_dirty),
            'changed_fields': sorted(church_fields) or ['legacy'],
            'date': (max(dates) if dates else timezone.now()).date().isoformat(),
        })
    for member in member_dirty:
        date = member.card_digital_needs_resend_at or timezone.now()
        alerts.append({
            'type': 'card_member_changed',
            'member_id': member.id,
            'member_name': member.name,
            'changed_fields': list(member.card_digital_changed_fields or []),
            'date': date.date().isoformat(),
        })

    info_members = (
        Member.objects.filter(
            church=church,
            card_digital_info_changed_at__isnull=False,
        )
        .order_by('name')
    )
    info_fields = set()
    info_count = 0
    info_date = None
    for member in info_members:
        fields = list(member.card_digital_info_fields or [])
        if not fields:
            continue
        info_count += 1
        info_fields.update(fields)
        if member.card_digital_info_changed_at:
            if info_date is None or member.card_digital_info_changed_at > info_date:
                info_date = member.card_digital_info_changed_at
    if info_count:
        alerts.append({
            'type': 'card_config_info_changed',
            'count': info_count,
            'changed_fields': sorted(info_fields),
            'date': (info_date or timezone.now()).date().isoformat(),
        })

    blocked_links = (
        CardAccessLink.objects.filter(
            church=church,
            state=CardAccessLink.State.BLOCKED,
        )
        .select_related('anchor_member')
        .order_by('-blocked_at', '-created_at')
    )
    for link in blocked_links:
        if link.recipient_phone and CardAccessLink.objects.filter(
            church=church,
            recipient_phone=link.recipient_phone,
        ).exclude(pk=link.pk).filter(created_at__gt=link.created_at).exists():
            continue
        alerts.append({
            'type': 'card_link_blocked',
            'link_id': link.id,
            'member_id': link.anchor_member_id,
            'member_name': link.anchor_member.name,
            'recipient_phone_masked': mask_phone(link.recipient_phone or ''),
            'date': (link.blocked_at or link.created_at).date().isoformat(),
        })

    if visitor_scope and church is not None:
        alerts.extend(compute_visitor_alerts(church, today=today))

    if include_loans and church is not None:
        open_loans = (
            Loan.objects.filter(church=church, returned_at__isnull=True)
            .select_related('item', 'member')
        )
        for loan in open_loans:
            if loan.expected_return == today:
                alert_type = 'loan_return_today'
            elif loan.expected_return < today:
                alert_type = 'loan_return_overdue'
            elif loan.expected_return <= today + datetime.timedelta(
                days=ALERT_UPCOMING_DAYS - 1,
            ):
                alert_type = 'loan_return_soon'
            else:
                continue
            alerts.append({
                'type': alert_type,
                'loan_id': loan.id,
                'item_id': loan.item_id,
                'item_name': loan.item.name,
            'borrower_name': loan.borrower_display,
            'date': loan.expected_return.isoformat(),
        })

    if include_library_loans and church is not None:
        from library.models import BookLoan

        open_book_loans = (
            BookLoan.objects.filter(church=church, returned_at__isnull=True)
            .select_related('book', 'member')
        )
        for loan in open_book_loans:
            if loan.expected_return == today:
                alert_type = 'library_loan_return_today'
            elif loan.expected_return < today:
                alert_type = 'library_loan_return_overdue'
            elif loan.expected_return <= today + datetime.timedelta(
                days=ALERT_UPCOMING_DAYS - 1,
            ):
                alert_type = 'library_loan_return_soon'
            else:
                continue
            alerts.append({
                'type': alert_type,
                'loan_id': loan.id,
                'book_id': loan.book_id,
                'book_title': loan.book.title,
                'borrower_name': loan.borrower_display,
                'date': loan.expected_return.isoformat(),
            })

    return alerts


# ---------------------------------------------------------------------------
# Comunicação semiautomática via WhatsApp (funil pastoral)
# ---------------------------------------------------------------------------

DEFAULT_MESSAGE_TEMPLATES = [
    {
        'title': 'Aniversário',
        'category': 'BIRTHDAY',
        'content': (
            '🎉 Feliz aniversário, {{PRIMEIRO_NOME}}! Que Deus abençoe o seu novo ano '
            'de vida com muita paz, saúde e alegria.\n\nUm abraço carinhoso de toda a '
            'família {{IGREJA}}. 🙏'
        ),
    },
    {
        'title': 'Boas-Vindas',
        'category': 'WELCOME',
        'content': (
            '🙏 Que alegria ter você conosco na {{IGREJA}}, {{NOME}}! Ficamos muito '
            'felizes com a sua chegada. Se precisar de alguma ajuda ou quiser conversar, '
            'estamos por aqui. 😊'
        ),
    },
    {
        'title': 'Cuidado / Ausência',
        'category': 'CARE',
        'content': (
            '💙 Oi, {{PRIMEIRO_NOME}}! Sentimos a sua falta por aqui e queremos saber '
            'como você está. Se precisar conversar, orar ou de qualquer ajuda, estamos '
            'bem pertinho. Um abraço da {{IGREJA}}.'
        ),
    },
    {
        'title': 'Lembrete de Acompanhamento',
        'category': 'DISCIPLER_REMINDER',
        'content': (
            '🙏 Olá, {{PRIMEIRO_NOME}}! Um visitante sob seu acompanhamento está em '
            'atendimento crítico. Se possível, entre em contato e registre o '
            'acompanhamento em breve. Gratidão da equipe da {{IGREJA}}.'
        ),
    },
    {
        'title': 'Aviso de Aula (EBD)',
        'category': 'EBD_CLASS_ANNOUNCEMENT',
        'content': (
            '📖 {{PRIMEIRO_NOME}}, neste domingo a {{IGREJA}} realizará a Escola '
            'Bíblica Dominical! Teremos turmas para todas as idades e uma palavra '
            'abençoada para você. Venha participar! 🙌'
        ),
    },
    {
        'title': 'Resgate de Ausência (EBD)',
        'category': 'EBD_ABSENCE_RESCUE',
        'content': (
            '👋 Oi, {{PRIMEIRO_NOME}}! Sentimos a sua falta na Escola Bíblica '
            'Dominical da {{IGREJA}}. Queremos saber como você está e te esperamos '
            'de braços abertos na próxima aula. 📖😊'
        ),
    },
    {
        'title': 'Aniversariante da Semana (EBD)',
        'category': 'EBD_BIRTHDAY',
        'content': (
            '🎉 Aniversariante da semana, parabéns, {{PRIMEIRO_NOME}}! Que Deus '
            'abençoe o seu novo ano de vida. Te esperamos na Escola Bíblica '
            'Dominical da {{IGREJA}}! 📖🙏'
        ),
    },
]


def normalize_whatsapp_phone(phone) -> str | None:
    """Normaliza telefone para o formato do wa.me: só dígitos, com DDI 55.

    Aceita máscaras como `(83) 99800-1234` e devolve `5583998001234` (12–15
    dígitos). Retorna `None` quando o telefone é inválido/vazio.
    """
    digits = re.sub(r'\D', '', phone or '')
    if len(digits) in (10, 11):
        digits = f'55{digits}'
    if len(digits) < 12 or len(digits) > 15:
        return None
    return digits


def render_message_template(content, member, church, extra=None) -> str:
    """Interpola os tokens `{{NOME}}`, `{{PRIMEIRO_NOME}}`, `{{IGREJA}}` e
    `{{CIDADE}}` (mais tokens extras via `extra`, ex.: `{{CLASSE}}`)."""
    name = (member.name or '') if member else ''
    return render_message_with_tokens(content, name, church, extra=extra)


def render_message_with_tokens(content, name, church, extra=None) -> str:
    """Interpola os tokens da mensagem a partir de um nome qualquer."""
    name = (name or '').strip()
    first_name = name.split(' ', 1)[0]
    replacements = {
        '{{NOME}}': name,
        '{{PRIMEIRO_NOME}}': first_name,
        '{{IGREJA}}': church.name if church else '',
        '{{CIDADE}}': getattr(church, 'city', '') or '',
    }
    for key, value in (extra or {}).items():
        replacements['{{' + key + '}}'] = value
    result = content or ''
    for token, value in replacements.items():
        result = result.replace(token, value)
    return result


def build_whatsapp_url(phone, message) -> str:
    """Monta a URL `https://wa.me/<telefone>?text=...` com o texto codificado.

    A codificação via `quote(message)` preserva acentuação, emojis e quebras de
    linha (`%0A`) aceitos pelo WhatsApp.
    """
    from urllib.parse import quote  # noqa: PLC0415

    digits = normalize_whatsapp_phone(phone)
    if not digits:
        raise ValueError('Telefone de WhatsApp inválido.')
    if not message:
        return f'https://wa.me/{digits}'
    return f'https://wa.me/{digits}?text={quote(message)}'


def get_or_create_default_message_templates(church):
    """Cria os modelos de mensagem padrão (PT) para uma igreja, se não existirem.

    Idempotente: usa `get_or_create` por `(church, category)` e preserva
    quaisquer templates que a Secretaria já tenha criado/customizado.
    """
    from .models import MessageTemplate  # noqa: PLC0415

    created = []
    for data in DEFAULT_MESSAGE_TEMPLATES:
        defaults = {k: v for k, v in data.items() if k != 'category'}
        template, was_created = MessageTemplate.objects.get_or_create(
            church=church,
            category=data['category'],
            defaults=defaults,
        )
        if was_created:
            created.append(template)
    return created


def compute_secretary_actions(church, today=None):
    """Ações recomendadas para o painel da Secretaria.

    Devolve listas de membros acionáveis (com telefone), para o envio
    semiautomático via WhatsApp:
      - birthdays_today: aniversariantes do dia;
      - absent_pending_contact: estágio ABSENT_CARE sem contato há >15 dias;
      - new_visitors: estágios VISITOR/INTEGRATION sem contato há >7 dias;
      - cards_expiring: igreja com carteirinha vencendo em <=30 dias (mesma
        janela dos alertas) — lista os membros ativos com matrícula.
    `today` pode ser passado (date) para testes determinísticos.
    """
    import datetime  # noqa: PLC0415
    from django.utils import timezone  # noqa: PLC0415

    from .models import Member  # noqa: PLC0415

    if today is None:
        today = timezone.localdate()

    def item(member, category_hint):
        return {
            'member_id': member.id,
            'name': member.name,
            'photo': cloudinary_url(getattr(member, 'photo', None)),
            'photo_position_x': member.photo_position_x,
            'photo_position_y': member.photo_position_y,
            'phone': member.phone,
            'lifecycle_stage': member.lifecycle_stage,
            'category_hint': category_hint,
        }

    members = (
        Member.objects.filter(church=church, status=Member.Status.ACTIVE)
        .exclude(phone__exact='')
        .order_by('name')
    )
    today_md = _month_day(today)

    birthdays_today = [
        item(m, 'BIRTHDAY')
        for m in members
        if m.birth_date is not None and _month_day(m.birth_date) == today_md
    ]

    absent_pending_contact = [
        item(m, 'CARE')
        for m in members.filter(lifecycle_stage=Member.LifecycleStage.ABSENT_CARE)
        if (
            m.last_contact_at is None
            or m.last_contact_at.date() < today - datetime.timedelta(days=15)
        )
    ]

    new_visitors = []
    for m in members.filter(
        lifecycle_stage__in=[
            Member.LifecycleStage.VISITOR,
            Member.LifecycleStage.INTEGRATION,
        ],
    ):
        if (
            m.last_contact_at is None
            or m.last_contact_at.date() < today - datetime.timedelta(days=7)
        ):
            new_visitors.append(item(m, 'WELCOME'))

    cards_expiring = []
    expiry = getattr(church, 'card_valid_until', None)
    if expiry is not None and expiry <= today + datetime.timedelta(
        days=ALERT_CARD_VALIDITY_WINDOW_DAYS
    ):
        cards_expiring = [
            item(m, 'CARD_EXPIRING')
            for m in members.exclude(card_number__isnull=True).exclude(card_number='')
        ]

    return {
        'birthdays_today': birthdays_today,
        'absent_pending_contact': absent_pending_contact,
        'new_visitors': new_visitors,
        'cards_expiring': cards_expiring,
    }


# ---------------------------------------------------------------------------
# Declaração / comprovante de membresia (PDF)
# ---------------------------------------------------------------------------

_MONTH_PT = [
    None, 'janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho',
    'agosto', 'setembro', 'outubro', 'novembro', 'dezembro',
]


def member_age(birth_date, on=None):
    """Idade do membro em anos (None quando não há data de nascimento).

    Aceita `on` injetável para testes (data de referência).
    """
    from datetime import date  # noqa: PLC0415

    if birth_date is None:
        return None
    today = on or date.today()
    had = (today.month, today.day) < (birth_date.month, birth_date.day)
    return today.year - birth_date.year - int(had)


def build_membership_declaration_pdf(
    member,
    signer_name='',
    signer_role='Pastor Responsável',
    on=None,
) -> bytes:
    """Gera o PDF da declaração de membresia (xhtml2pdf)."""
    from io import BytesIO

    from django.utils import timezone

    from xhtml2pdf import pisa

    from .models import Member

    today = on or timezone.localdate()
    entry = member.get_church_entry_display() if member.church_entry else ''
    if member.church_entry == Member.ChurchEntry.OUTRO and member.church_entry_other:
        entry = member.church_entry_other

    context = {
        'church': member.church,
        'member': member,
        'entry_label': entry,
        'protocol': f'{member.id:04d}/{today.year}',
        'emitted_date': (
            f'{today.day} de {_MONTH_PT[today.month]} de {today.year}'
        ),
        'signer_name': signer_name,
        'signer_role': signer_role,
    }

    html = render_to_string('accounts/membership_declaration.html', context)
    output = BytesIO()
    status = pisa.CreatePDF(html, dest=output, encoding='utf-8')
    if status.err:
        raise RuntimeError('Erro ao gerar o PDF da declaração de membresia.')
    return output.getvalue()


def build_members_report_pdf(church, members, on=None) -> bytes:
    """Gera o PDF do rol de membros da igreja (xhtml2pdf).

    `members` é uma QuerySet já escopada/filtrada pela view (somente os
    membros que devem constar no relatório).
    """
    from io import BytesIO

    from django.utils import timezone

    from xhtml2pdf import pisa

    today = on or timezone.localdate()
    total = members.count() if hasattr(members, 'count') else len(members)
    context = {
        'church': church,
        'members': members,
        'total': total,
        'generated_date': (
            f'{today.day} de {_MONTH_PT[today.month]} de {today.year}'
        ),
    }

    html = render_to_string('accounts/members_report.html', context)
    output = BytesIO()
    status = pisa.CreatePDF(html, dest=output, encoding='utf-8')
    if status.err:
        raise RuntimeError('Erro ao gerar o PDF do rol de membros.')
    return output.getvalue()


def build_prayer_book_pdf(church, requests, on=None) -> bytes:
    """Gera o PDF do Caderno de Oração com os motivos ativos (xhtml2pdf).

    `requests` é uma QuerySet/lista já escopada pela view (somente pedidos
    ativos da igreja ativa).
    """
    from io import BytesIO

    from django.utils import timezone

    from xhtml2pdf import pisa

    today = on or timezone.localdate()
    requests = list(requests)
    request_list = []
    for request in requests:
        request_list.append({
            'requester_display': (
                'Anônimo (Sigilo)' if request.is_anonymous else request.requester_name
            ),
            'get_category_display': request.get_category_display(),
            'description': request.description,
            'wants_visit': request.wants_visit,
            'neighborhood': request.neighborhood,
            'preferred_period': request.preferred_period,
            'get_preferred_period_display': request.get_preferred_period_display(),
            'created_at': request.created_at,
        })
    context = {
        'church': church,
        'requests': request_list,
        'generated_date': (
            f'{today.day} de {_MONTH_PT[today.month]} de {today.year}'
        ),
    }

    html = render_to_string('accounts/prayer_book.html', context)
    output = BytesIO()
    status = pisa.CreatePDF(html, dest=output, encoding='utf-8')
    if status.err:
        raise RuntimeError('Erro ao gerar o PDF do caderno de oração.')
    return output.getvalue()


# ---------------------------------------------------------------------------
# Transferência de membresia entre igrejas
# ---------------------------------------------------------------------------

def issue_member_transfer(source_church, member, target_church) -> object:
    """Emita uma transferência de membresia (origem → destino)."""
    from datetime import date  # noqa: PLC0415

    from django.utils import timezone  # noqa: PLC0415

    from rest_framework.exceptions import ValidationError  # noqa: PLC0415

    from .models import Member, MemberTransfer  # noqa: PLC0415

    if member.church_id != source_church.id:
        raise ValidationError(
            {'member_id': 'O membro não pertence à sua igreja ativa.'}
        )
    if member.status != Member.Status.ACTIVE:
        raise ValidationError(
            {'member_id': 'Apenas membros ativos podem ser transferidos.'}
        )
    if target_church.id == source_church.id:
        raise ValidationError(
            {'target_church_id': 'A igreja de destino deve ser diferente da atual.'}
        )
    if target_church.status != 'ACTIVE':
        raise ValidationError(
            {'target_church_id': 'A igreja de destino precisa estar ativa.'}
        )
    pending = MemberTransfer.objects.filter(
        source_member=member, status=MemberTransfer.Status.PENDING,
    ).exists()
    if pending:
        raise ValidationError(
            {'member_id': 'Este membro já possui uma transferência pendente.'}
        )

    today = date.today()
    return MemberTransfer.objects.create(
        source_church=source_church,
        source_member=member,
        target_church=target_church,
        member_name=member.name,
        member_cpf=member.cpf,
        member_rg=member.rg,
        member_birth_date=member.birth_date,
        member_baptism_date=member.baptism_date,
        member_phone=member.phone,
        member_email=member.email,
        member_profession=member.profession,
        member_father_name=member.father_name,
        member_mother_name=member.mother_name,
        member_street=member.street,
        member_number=member.number,
        member_complement=member.complement,
        member_neighborhood=member.neighborhood,
        member_city=member.city,
        member_state=member.state,
        member_cep=member.cep,
        member_notes=member.notes or f'Emitida em {today:%d/%m/%Y}.',
    )


def receive_member_transfer(target_church, transfer, by_user) -> object:
    """Recebe a transferência na igreja de destino: cria o membro no rol e
    inativa o membro de origem."""
    from django.utils import timezone  # noqa: PLC0415

    from rest_framework.exceptions import PermissionDenied, ValidationError  # noqa: PLC0415

    from .models import Member, MemberTransfer  # noqa: PLC0415

    if transfer.target_church_id != target_church.id:
        raise PermissionDenied('Esta transferência não é destinada à sua igreja.')
    if transfer.status != MemberTransfer.Status.PENDING:
        raise ValidationError({'detail': 'Esta transferência não está pendente.'})

    with db_transaction.atomic():
        member = Member.objects.create(
            church=target_church,
            card_number=next_member_card_number(target_church),
            name=transfer.member_name,
            cpf=transfer.member_cpf,
            rg=transfer.member_rg,
            birth_date=transfer.member_birth_date,
            baptism_date=transfer.member_baptism_date,
            phone=transfer.member_phone,
            email=transfer.member_email,
            profession=transfer.member_profession,
            father_name=transfer.member_father_name,
            mother_name=transfer.member_mother_name,
            street=transfer.member_street,
            number=transfer.member_number,
            complement=transfer.member_complement,
            neighborhood=transfer.member_neighborhood,
            city=transfer.member_city,
            state=transfer.member_state,
            cep=transfer.member_cep,
            notes=transfer.member_notes,
            church_entry=Member.ChurchEntry.TRANSFERENCIA,
            status=Member.Status.ACTIVE,
        )
        transfer.status = MemberTransfer.Status.RECEIVED
        transfer.received_at = timezone.now()
        transfer.received_by = by_user
        transfer.save(update_fields=['status', 'received_at', 'received_by'])
        Member.objects.filter(
            pk=transfer.source_member_id,
            church=transfer.source_church,
        ).update(status=Member.Status.INACTIVE)
    geocode_member_and_save(member)
    return member


def cancel_member_transfer(source_church, transfer, by_user) -> None:
    from django.utils import timezone  # noqa: PLC0415

    from rest_framework.exceptions import PermissionDenied, ValidationError  # noqa: PLC0415

    from .models import MemberTransfer  # noqa: PLC0415

    if transfer.source_church_id != source_church.id:
        raise PermissionDenied('Você não pode cancelar esta transferência.')
    if transfer.status != MemberTransfer.Status.PENDING:
        raise ValidationError({'detail': 'Esta transferência não está pendente.'})
    transfer.status = MemberTransfer.Status.CANCELED
    transfer.canceled_at = timezone.now()
    transfer.canceled_by = by_user
    transfer.save(update_fields=['status', 'canceled_at', 'canceled_by'])


def build_base_pdf_certificate(certificate) -> bytes:
    """Compila o PDF final de um certificado no modo BASE_PDF.

    Lê o documento base enviado pela igreja (Cloudinary Raw) e sobrepõe os
    dados do registro com reportlab, mesclando cada página gerada à base via
    pypdf. Retorna o conteúdo do PDF em bytes (pronto para salvar no storage).
    """
    from io import BytesIO

    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    from .models import CertificateTemplate

    template = certificate.template
    if template is None or template.layout_mode != CertificateTemplate.LayoutMode.BASE_PDF:
        raise ValueError('Certificado sem template BASE_PDF.')
    if not template.base_pdf or not template.base_pdf.name:
        raise ValueError('O template não possui documento base em PDF.')

    def _wrap_text(text, max_width, size):
        words = (text or '').split()
        lines = []
        current = ''
        for word in words:
            candidate = f'{current} {word}'.strip()
            if stringWidth(candidate, 'Helvetica', size) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines

    source = template.base_pdf
    source.seek(0)
    reader = PdfReader(source)
    if not reader.pages:
        raise ValueError('O documento base não possui páginas.')

    church = certificate.church
    type_display = certificate.get_certificate_type_display()
    event_date = certificate.event_date.strftime('%d/%m/%Y')
    created_date = certificate.created_at.date().strftime('%d/%m/%Y')
    place = ', '.join(
        p for p in (church.city, church.state) if p
    )
    registry_bits = [
        (certificate.registry_number, 'Termo'),
        (certificate.registry_page, 'Folha'),
        (certificate.registry_book, 'Livro'),
    ]
    registry_parts = []
    for value, label in registry_bits:
        if value:
            registry_parts.append(f'{label} {value}')
    registry_line = ' | '.join(registry_parts)

    def _wrap_groups(lines, max_width):
        groups = []
        for line in lines:
            for piece in _wrap_text(line, max_width, 11):
                groups.append((piece, 11))
        return groups

    lines_below = [
        (f'{type_display}', 'Helvetica-Bold', 20, 0.62, 0.80, 0.13),
        ('', '', 10, 0, 0, 0),
        (f'{church.name}', 'Helvetica', 14, 0.12, 0.31, 0.48),
        (f'Rua: {place}' if place else '', 'Helvetica', 11, 0.2, 0.2, 0.2),
        ('', '', 10, 0, 0, 0),
        ('CONCEDE O PRESENTE CERTIFICADO A', 'Helvetica', 11, 0.2, 0.2, 0.2),
        (certificate.recipient_name, 'Helvetica-Bold', 26, 0.12, 0.31, 0.48),
        ('de', 'Helvetica', 11, 0.2, 0.2, 0.2),
        ('', '', 10, 0, 0, 0),
    ]
    context_lines = []
    if certificate.member and certificate.member.card_number:
        context_lines.append(f'Matrícula: {certificate.member.card_number}')
    if certificate.father_name or certificate.mother_name:
        parents = ' e '.join(
            p for p in (certificate.father_name, certificate.mother_name) if p
        )
        context_lines.append(f'Filho(a) de: {parents}')
    if certificate.officiant_name:
        context_lines.append(f'Oficiada pelo Ministro: {certificate.officiant_name}')
    context_lines.append(f'Data: {event_date}')
    if registry_line:
        context_lines.append(f'Registro: {registry_line}')
    if certificate.scripture_verse:
        context_lines.append(certificate.scripture_verse)

    writer = PdfWriter()
    for page in reader.pages:
        width = float(page.mediabox.width)
        height = float(page.mediabox.height)
        overlay_stream = BytesIO()
        c = canvas.Canvas(overlay_stream, pagesize=(width, height))
        c.translate(0, 0)

        c.setFillColorRGB(1, 1, 1, alpha=0.42)
        block_pad_x = width * 0.06
        block_pad_y = height * 0.18
        c.roundRect(
            block_pad_x, block_pad_y,
            width - 2 * block_pad_x, height - 2 * block_pad_y,
            width * 0.01, stroke=0, fill=1,
        )

        c.setFillColorRGB(0.12, 0.31, 0.48)
        c.setStrokeColorRGB(0.69, 0.55, 0.25)
        c.setLineWidth(0.8)
        c.roundRect(
            block_pad_x, block_pad_y,
            width - 2 * block_pad_x, height - 2 * block_pad_y,
            width * 0.01, stroke=1, fill=0,
        )

        block_height = height - 2 * block_pad_y
        content_height = block_pad_y + block_height - height * 0.06
        for text, font, size, r, g, b in lines_below:
            if not text:
                content_height -= size + 4
                continue
            c.setFont(font, size)
            c.setFillColorRGB(r, g, b)
            c.drawCentredString(width / 2, content_height - size, text)
            content_height -= size + 8

        if context_lines:
            content_height -= 8
            for text, size in _wrap_groups(context_lines, width - 2 * block_pad_x):
                c.setFont('Helvetica', size)
                c.setFillColorRGB(0.2, 0.2, 0.2)
                c.drawCentredString(width / 2, content_height - size, text)
                content_height -= size + 6

        c.setFont('Helvetica', 9)
        c.setFillColorRGB(0.4, 0.4, 0.4)
        c.drawCentredString(
            width / 2,
            5,
            f'Certificado emitido via Gestão IDB em {created_date}',
        )

        c.showPage()
        c.save()
        overlay_stream.seek(0)
        overlay_page = PdfReader(overlay_stream).pages[0]
        page.merge_page(overlay_page)
        writer.add_page(page)

    output = BytesIO()
    writer.write(output)
    return output.getvalue()


# ---------------------------------------------------------------------------
# Escola Bíblica Dominical (EBD): WhatsApp semiautomático + relatório mensal
# ---------------------------------------------------------------------------

SUNDAY_SCHOOL_TEMPLATES = [
    {
        'title': 'Aviso de Aula (EBD)',
        'category': 'EBD_CLASS_ANNOUNCEMENT',
        'content': (
            '🙏 {{PRIMEIRO_NOME}}, amanhã temos Escola Bíblica Dominical! '
            'Esperamos você na classe {{CLASSE}}.\n\n'
            'Tema da próxima aula: {{TEMA}}\nUm abraço de toda a turma 💙'
        ),
    },
    {
        'title': 'Resgate de Ausência (EBD)',
        'category': 'EBD_ABSENCE_RESCUE',
        'content': (
            '💙 Oi, {{PRIMEIRO_NOME}}! Sentimos a sua falta na EBD, na classe '
            '{{CLASSE}}. Queremos saber como você está. Se precisar conversar, '
            'orar ou de qualquer ajuda, estamos bem pertinho. Um abraço da {{IGREJA}}.'
        ),
    },
    {
        'title': 'Aniversariante da Semana (EBD)',
        'category': 'EBD_BIRTHDAY',
        'content': (
            '🎉 Feliz aniversário, {{PRIMEIRO_NOME}}! Que Deus abençoe o seu novo '
            'ano de vida com muita paz e alegria.\n\nÉ um presente ter você na '
            'classe {{CLASSE}}. Com carinho, {{PROFESSOR}} 🎂'
        ),
    },
]


def default_sunday_school_content(kind) -> str:
    for data in SUNDAY_SCHOOL_TEMPLATES:
        if data['category'] == kind:
            return data['content']
    return ''


def build_sunday_school_whatsapp_url(
    kind, enrollment, church, topic='', template_content=None,
) -> str | None:
    """Monta a URL `wa.me` com o template EBD renderizado para um aluno.

    `kind` deve ser uma categoria de `MessageTemplate` EBD (ex.:
    `EBD_ABSENCE_RESCUE`). Sem modelo ativo, usa o texto padrão embutido.
    """
    from .models import MessageTemplate  # noqa: PLC0415

    phone = normalize_whatsapp_phone(enrollment.phone)
    if not phone:
        return None
    if template_content is None:
        template = MessageTemplate.objects.filter(
            church=church,
            category=kind,
            is_active=True,
        ).first()
        template_content = template.content if template else None
    content = template_content or default_sunday_school_content(kind) or ''
    extra = {
        'CLASSE': enrollment.sunday_school_class.name,
        'TEMA': topic or '',
        'PROFESSOR': enrollment.sunday_school_class.teacher_name or '',
    }
    message = render_message_with_tokens(content, enrollment.student_name, church, extra=extra)
    return build_whatsapp_url(phone, message)


def _sundays_of_month(year, month):
    import datetime  # noqa: PLC0415

    if month == 12:
        last_day = datetime.date(year + 1, 1, 1) - datetime.timedelta(days=1)
    else:
        last_day = datetime.date(year, month + 1, 1) - datetime.timedelta(days=1)
    days = []
    current = datetime.date(year, month, 1)
    while current <= last_day:
        if current.weekday() == 6:
            days.append(current)
        current += datetime.timedelta(days=1)
    return days


def build_sunday_school_monthly_report(church, year, month, class_id=None):
    """Matriz de frequência mensal (aluno × domingos) por classe de EBD.

    Retorna, por classe: colunas (domingos do mês com/sem aula), alunos com a
    grade de P/F, % de presença, totais de oferta/materiais/visitantes e risco
    de evasão (3+ faltas consecutivas entre os domingos com aula).
    """
    from decimal import Decimal  # noqa: PLC0415
    from datetime import date  # noqa: PLC0415

    from .models import SundaySchoolClass, SundaySchoolEnrollment, SundaySchoolSession  # noqa: PLC0415

    from .models import SundaySchoolAttendance  # noqa: PLC0415

    classes_qs = SundaySchoolClass.objects.filter(church=church).order_by('name')
    if class_id is not None:
        classes_qs = classes_qs.filter(pk=class_id)

    sundays = _sundays_of_month(year, month)
    report = {
        'year': year,
        'month': month,
        'month_name': _MONTH_PT[month] if 1 <= month <= 12 else str(month),
        'classes': [],
    }

    for sunday_class in classes_qs:
        sessions = list(
            SundaySchoolSession.objects.filter(
                sunday_school_class=sunday_class,
                date__year=year,
                date__month=month,
            ).order_by('date')
        )
        sessions_by_date = {session.date: session for session in sessions}
        attendance_map = {
            session.id: {
                a.enrollment_id: a
                for a in SundaySchoolAttendance.objects.filter(session=session)
            }
            for session in sessions
        }
        session_count = len(sessions)

        columns = []
        for day in sundays:
            session = sessions_by_date.get(day)
            columns.append({
                'date': day.isoformat(),
                'session_id': session.id if session else None,
                'topic': session.topic if session else '',
            })

        enrollments = list(
            SundaySchoolEnrollment.objects.filter(
                sunday_school_class=sunday_class,
                is_active=True,
            ).order_by('student_name')
        )

        students = []
        for enrollment in enrollments:
            row = []
            present_count = 0
            consecutive_absences = 0
            max_absences = 0
            for column in columns:
                session = sessions_by_date.get(date.fromisoformat(column['date']))
                if session is None:
                    row.append(None)
                    continue
                attendance = attendance_map[session.id].get(enrollment.id)
                is_present = bool(attendance and attendance.is_present)
                row.append(is_present)
                if is_present:
                    present_count += 1
                    consecutive_absences = 0
                else:
                    consecutive_absences += 1
                    max_absences = max(max_absences, consecutive_absences)

            presence_percent = round(present_count * 100 / session_count, 1) if session_count else 0
            risk = max_absences >= 3
            whatsapp_url = None
            if risk:
                whatsapp_url = build_sunday_school_whatsapp_url(
                    'EBD_ABSENCE_RESCUE', enrollment, church,
                )
            students.append({
                'enrollment_id': enrollment.id,
                'student_name': enrollment.student_name,
                'phone': enrollment.phone or '',
                'whatsapp_url': whatsapp_url,
                'attendance': row,
                'present_count': present_count,
                'total_sessions': session_count,
                'presence_percent': presence_percent,
                'consecutive_absences': max_absences,
                'risk_evasion': risk,
            })

        students.sort(key=lambda s: s['presence_percent'])

        class_entry = {
            'class_id': sunday_class.id,
            'class_name': sunday_class.name,
            'category_display': sunday_class.get_category_display(),
            'teacher_name': sunday_class.teacher_name,
            'room_location': sunday_class.room_location,
            'columns': columns,
            'students': students,
            'offering_total': str(
                sum((s.offering_amount for s in sessions), Decimal('0.00'))
            ),
            'visitors_total': sum(s.visitors_count for s in sessions),
            'session_count': session_count,
        }
        if sessions:
            class_entry['avg_bibles'] = round(
                sum(s.bibles_count for s in sessions) / len(sessions), 1
            )
            class_entry['avg_magazines'] = round(
                sum(s.magazines_count for s in sessions) / len(sessions), 1
            )
        else:
            class_entry['avg_bibles'] = 0
            class_entry['avg_magazines'] = 0
        report['classes'].append(class_entry)

    return report


def build_sunday_school_report_pdf(church, report) -> bytes:
    """Gera o PDF do Relatório Mensal de EBD (xhtml2pdf)."""
    from io import BytesIO  # noqa: PLC0415

    from django.utils import timezone  # noqa: PLC0415

    from xhtml2pdf import pisa  # noqa: PLC0415

    context = {
        'church': church,
        'report': report,
        'generated_date': (
            f'{timezone.localdate().day} de {_MONTH_PT[timezone.localdate().month]} '
            f'de {timezone.localdate().year}'
        ),
    }
    html = render_to_string('accounts/sunday_school_report.html', context)
    output = BytesIO()
    pisa_status = pisa.CreatePDF(html, dest=output, encoding='utf-8')
    if pisa_status.err:
        raise RuntimeError('Erro ao gerar o PDF do relatório mensal de EBD.')
    return output.getvalue()


# Email, profissão e escolaridade deixaram de ser consideradas pendências.
MEMBER_PROFILE_OPTIONAL_FIELDS = (
    'birth_date', 'baptism_date', 'cpf', 'born_in_city',
    'born_in_state', 'marital_status',
    'marriage_date', 'mother_name', 'church_entry',
    'street', 'number', 'neighborhood', 'city', 'state', 'cep',
)

# A data pode ser informada para ambos os casos, mas só é pendência para batismo.
BAPTISM_DATE_ENTRIES = ('BATISMO',)

MEMBER_DUPLICATE_FIELDS = (
    ('name_duplicate', 'name', 'name'),
    ('cpf_duplicate', 'cpf', 'cpf'),
    ('rg_duplicate', 'rg', 'rg'),
    ('phone_duplicate', 'phone', 'phone'),
)

SUBMISSION_DUPLICATE_FIELDS = (
    ('name_exists', 'name', 'name'),
    ('cpf_exists', 'cpf', 'cpf'),
    ('email_exists', 'email', 'email'),
)


def _analysis_text(value):
    text = unicodedata.normalize('NFKD', str(value or '')).encode('ascii', 'ignore').decode('ascii')
    return text.strip().lower()


def _analysis_name(value):
    return re.sub(r'\s+', ' ', _analysis_text(value))


def _analysis_code(value):
    return re.sub(r'[^a-z0-9]', '', _analysis_text(value))


def _analysis_digits(value):
    return re.sub(r'\D', '', str(value or ''))


def _analysis_entry(pk, name, card_number):
    return {
        'id': pk,
        'name': name or '',
        'card_number': card_number or '',
    }


def build_member_analysis_index(members):
    index = {
        'name': {},
        'cpf': {},
        'rg': {},
        'email': {},
        'phone': {},
        'by_id': {},
    }
    for member in members:
        entry = _analysis_entry(member.pk, member.name, member.card_number)
        index['by_id'][member.pk] = entry
        values = (
            ('name', _analysis_name(member.name)),
            ('cpf', _analysis_code(member.cpf)),
            ('rg', _analysis_code(member.rg)),
            ('email', (member.email or '').strip().lower()),
            ('phone', _analysis_digits(member.phone)),
        )
        for key, value in values:
            if value:
                index[key].setdefault(value, []).append(entry)
    return index


def _analysis_matches(index, key, value, exclude_id=None):
    normalized = _analysis_name(value) if key == 'name' else _analysis_code(value) if key in ('cpf', 'rg') else (
        (value or '').strip().lower() if key == 'email' else _analysis_digits(value)
    )
    if not normalized:
        return []
    return [
        entry for entry in index.get(key, {}).get(normalized, [])
        if entry['id'] != exclude_id
    ]


def _analysis_issue(code, severity, **extra):
    issue = {'code': code, 'severity': severity}
    issue.update(extra)
    return issue


def _analysis_result(issues):
    return {
        'has_issues': bool(issues),
        'has_critical': any(issue['severity'] == 'critical' for issue in issues),
        'issues': issues,
    }


def _add_duplicate_issues(issues, index, exclude_id, fields, severity='critical'):
    for code, key, field in fields:
        matches = _analysis_matches(index, key, field[1], exclude_id)
        if matches:
            issues.append(_analysis_issue(code, severity, matches=matches, fields=[field[0]]))


def _missing_registered_names(index, names, exclude_id=None):
    missing = []
    seen = set()
    for name in names:
        display = str(name or '').strip()
        normalized = _analysis_name(display)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        if not _analysis_matches(index, 'name', normalized, exclude_id):
            missing.append(display)
    return missing


def _default_member_analysis_index(instance):
    from .models import Member

    church_id = getattr(instance, 'church_id', None)
    if church_id is None:
        return build_member_analysis_index([])
    return build_member_analysis_index(
        Member.objects.filter(church_id=church_id).exclude(is_sentinel=True)
    )


def member_analysis(member, index=None):
    from .models import Member

    if index is None:
        index = _default_member_analysis_index(member)
    issues = []
    duplicate_fields = tuple(
        (code, key, (field, getattr(member, field, '')))
        for code, key, field in MEMBER_DUPLICATE_FIELDS
    )
    _add_duplicate_issues(issues, index, member.pk, duplicate_fields)

    missing_fields = [
        field for field in MEMBER_PROFILE_OPTIONAL_FIELDS
        if not str(getattr(member, field, '') or '').strip()
    ]
    if (
        'marriage_date' in missing_fields
        and getattr(member, 'marital_status', '') != Member.MaritalStatus.CASADO
    ):
        missing_fields.remove('marriage_date')
    if (
        'baptism_date' in missing_fields
        and getattr(member, 'church_entry', None) not in BAPTISM_DATE_ENTRIES
    ):
        missing_fields.remove('baptism_date')
    if (
        getattr(member, 'church_entry', None) == 'OUTRO'
        and not str(getattr(member, 'church_entry_other', '') or '').strip()
    ):
        missing_fields.append('church_entry_other')
    if missing_fields:
        issues.append(_analysis_issue('missing_fields', 'alert', fields=missing_fields))

    if not _analysis_digits(member.phone):
        issues.append(_analysis_issue('phone_missing', 'critical', fields=['phone']))

    if not member.photo:
        issues.append(_analysis_issue('photo_missing', 'alert', fields=['photo']))

    if member.latitude is None or member.longitude is None:
        issues.append(_analysis_issue(
            'location_missing', 'alert', fields=['latitude', 'longitude'],
        ))

    if not member.ministry_areas.all():
        issues.append(_analysis_issue(
            'ministry_area_missing', 'alert', fields=['ministry_areas'],
        ))

    return _analysis_result(issues)


def submission_analysis(submission, index=None):
    if index is None:
        index = _default_member_analysis_index(submission)
    data = submission.data if isinstance(submission.data, dict) else {}
    issues = []
    duplicate_fields = tuple(
        (code, key, (field, data.get(field, '')))
        for code, key, field in SUBMISSION_DUPLICATE_FIELDS
    )
    _add_duplicate_issues(
        issues, index, submission.member_id, duplicate_fields, severity='alert',
    )

    mother = str(data.get('mother_name') or '').strip()
    if mother and not _analysis_matches(index, 'name', mother, submission.member_id):
        issues.append(_analysis_issue(
            'mother_without_registration', 'alert', names=[mother],
            fields=['mother_name'],
        ))

    relative_names = []
    for relative in data.get('relatives') or []:
        if isinstance(relative, dict) and str(relative.get('name') or '').strip():
            relative_names.append(str(relative['name']).strip())
    missing_relatives = _missing_registered_names(
        index, relative_names, submission.member_id,
    )
    if missing_relatives:
        issues.append(_analysis_issue(
            'relatives_without_registration', 'alert', names=missing_relatives,
        ))

    return _analysis_result(issues)


MEMBER_GEOCODE_CACHE_TTL = 60 * 60 * 24 * 7
MEMBER_GEOCODE_MIN_INTERVAL = 1.1
MEMBER_GEOCODE_TIMEOUT = 5


def member_location_query(member) -> str:
    street = ' '.join(
        filter(None, [str(member.street or '').strip(), str(member.number or '').strip()])
    ).strip()
    city_state = '/'.join(filter(None, [
        str(member.city or '').strip(), str(member.state or '').strip(),
    ]))
    parts = list(filter(None, [
        street,
        str(member.neighborhood or '').strip(),
        city_state,
        str(member.cep or '').strip(),
    ]))
    if not parts:
        return ''
    parts.append('Brasil')
    return ', '.join(parts)


def _join_location_parts(street, number, neighborhood, city, state, cep):
    street_number = ' '.join(filter(None, [street, number])).strip()
    detail = ', '.join(filter(None, [street_number, neighborhood]))
    city_state = '/'.join(filter(None, [city, state]))
    return ', '.join(filter(None, [detail, city_state, cep]))


def format_church_location_address(church):
    from .models import ChurchPublicLink

    profile_detail = ', '.join(filter(None, [
        ' '.join(filter(None, [church.street, church.number])).strip(),
        church.neighborhood,
        church.cep,
    ]))
    if profile_detail:
        return _join_location_parts(
            church.street, church.number, church.neighborhood,
            church.city, church.state, church.cep,
        )

    link = church.public_links.filter(
        link_type=ChurchPublicLink.LinkType.MAPS,
        is_active=True,
    ).order_by('order', 'id').first()
    if link is not None:
        link_detail = ', '.join(filter(None, [
            ' '.join(filter(None, [
                link.address_street, link.address_number,
            ])).strip(),
            link.address_neighborhood,
            link.address_cep,
        ]))
        if link_detail:
            return _join_location_parts(
                link.address_street, link.address_number,
                link.address_neighborhood, link.address_city,
                link.address_state, link.address_cep,
            )

    return '/'.join(filter(None, [church.city, church.state]))


def church_location_query(church):
    address = format_church_location_address(church).strip()
    if not address:
        return ''
    return f'{address}, Brasil'


def member_geocode_cache_key(member):
    return 'accounts:member-geocode:' + hashlib.sha256(
        member_location_query(member).encode('utf-8')
    ).hexdigest()


def church_geocode_cache_key(church):
    return 'accounts:church-geocode:' + hashlib.sha256(
        church_location_query(church).encode('utf-8')
    ).hexdigest()


def get_cached_member_geocode(member):
    query = member_location_query(member)
    if not query:
        return None
    return cache.get(member_geocode_cache_key(member))


def _wait_for_member_geocode_slot():
    last = cache.get('accounts:member-geocode:last-call')
    if isinstance(last, (int, float)):
        wait = MEMBER_GEOCODE_MIN_INTERVAL - (time.time() - last)
        if wait > 0:
            time.sleep(wait)
    cache.set('accounts:member-geocode:last-call', time.time(), 60)


def geocode_member_address(member):
    return _geocode_query(
        member_location_query(member), member_geocode_cache_key(member)
    )


def geocode_church_address(church):
    return _geocode_query(
        church_location_query(church), church_geocode_cache_key(church)
    )


def _geocode_query(query, cache_key):
    if not query:
        return None
    cached = cache.get(cache_key)
    if cached is not None:
        return None if cached == 'none' else cached

    _wait_for_member_geocode_slot()
    coords = None
    try:
        response = requests.get(
            'https://nominatim.openstreetmap.org/search',
            params={
                'q': query,
                'format': 'json',
                'limit': 1,
                'addressdetails': 0,
                'countrycodes': 'br',
            },
            headers={
                'User-Agent': getattr(
                    settings,
                    'MEMBER_GEOCODER_USER_AGENT',
                    'GestaoIDB/1.0 (member-map)',
                )
            },
            timeout=MEMBER_GEOCODE_TIMEOUT,
        )
        response.raise_for_status()
        results = response.json()
        if results:
            latitude = float(results[0]['lat'])
            longitude = float(results[0]['lon'])
            if -90 <= latitude <= 90 and -180 <= longitude <= 180:
                coords = (latitude, longitude)
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
        return None

    cache.set(cache_key, coords or 'none', MEMBER_GEOCODE_CACHE_TTL)
    return coords


def valid_member_coordinates(latitude, longitude):
    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError):
        return None
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        return None
    return latitude, longitude


def persist_member_geocode(
    member, latitude, longitude, force=False,
    source='GEOCODED',
):
    coords = valid_member_coordinates(latitude, longitude)
    if coords is None:
        return False
    from .models import Member

    queryset = Member.objects.filter(pk=member.pk)
    if not force:
        queryset = queryset.filter(
            latitude__isnull=True, longitude__isnull=True
        )
    if source not in Member.LocationSource.values:
        source = Member.LocationSource.GEOCODED
    updated = queryset.update(
        latitude=coords[0],
        longitude=coords[1],
        geocode_status=Member.GeocodeStatus.FOUND,
        geocoded_at=timezone.now(),
        location_source=source,
    )
    if updated:
        member.latitude, member.longitude = coords
        member.geocode_status = Member.GeocodeStatus.FOUND
        member.geocoded_at = timezone.now()
        member.location_source = source
    return bool(updated)


def set_member_geocode_status(member, status, source=None):
    from .models import Member

    if status not in Member.GeocodeStatus.values:
        return False
    values = {'geocode_status': status, 'geocoded_at': None}
    if source in Member.LocationSource.values:
        values['location_source'] = source
    updated = Member.objects.filter(pk=member.pk).update(**values)
    if updated:
        member.geocode_status = status
        if source in Member.LocationSource.values:
            member.location_source = source
        member.geocoded_at = None
    return bool(updated)


def geocode_member(member, force=False):
    from .models import Member

    result = {
        'id': member.pk,
        'status': 'error',
        'latitude': member.latitude,
        'longitude': member.longitude,
    }
    if (
        not force
        and member.latitude is not None
        and member.longitude is not None
    ):
        result['status'] = 'already_located'
        return result
    if not member_location_query(member):
        set_member_geocode_status(
            member, Member.GeocodeStatus.PENDING, Member.LocationSource.UNKNOWN
        )
        result['status'] = 'no_address'
        return result

    cache_key = member_geocode_cache_key(member)
    if force:
        cache.delete(cache_key)
    else:
        cached = cache.get(cache_key)
        if cached == 'none':
            set_member_geocode_status(
                member, Member.GeocodeStatus.NOT_FOUND
            )
            result['status'] = 'not_found'
            return result
        if cached is not None:
            coords = valid_member_coordinates(cached[0], cached[1]) \
                if isinstance(cached, (list, tuple)) and len(cached) == 2 \
                else None
            if coords and persist_member_geocode(member, coords[0], coords[1]):
                result.update({
                    'status': 'located',
                    'latitude': coords[0],
                    'longitude': coords[1],
                })
                return result

    try:
        coords = geocode_member_address(member)
    except Exception:
        set_member_geocode_status(member, Member.GeocodeStatus.ERROR)
        return result

    if not coords:
        status = (
            Member.GeocodeStatus.NOT_FOUND
            if cache.get(cache_key) == 'none'
            else Member.GeocodeStatus.ERROR
        )
        set_member_geocode_status(member, status)
        result['status'] = 'not_found' if status == Member.GeocodeStatus.NOT_FOUND else 'error'
        return result

    if persist_member_geocode(member, coords[0], coords[1]):
        result.update({
            'status': 'located',
            'latitude': coords[0],
            'longitude': coords[1],
        })
        return result
    set_member_geocode_status(member, Member.GeocodeStatus.ERROR)
    return result


def geocode_members(members, force=False, limit=None):
    results = []
    for index, member in enumerate(members):
        if limit and index >= limit:
            break
        results.append(geocode_member(member, force=force))
    return results


def geocode_member_and_save(member):
    result = geocode_member(member)
    return result['status'] == 'located'


def persist_church_geocode(church, latitude, longitude, force=False):
    coords = valid_member_coordinates(latitude, longitude)
    if coords is None:
        return False
    from .models import Church

    queryset = Church.objects.filter(pk=church.pk)
    if not force:
        queryset = queryset.filter(
            latitude__isnull=True, longitude__isnull=True
        )
    updated = queryset.update(
        latitude=coords[0], longitude=coords[1]
    )
    if updated:
        church.latitude, church.longitude = coords
    return bool(updated)


def geocode_church(church, force=False):
    result = {
        'id': 'church',
        'status': 'error',
        'latitude': church.latitude,
        'longitude': church.longitude,
    }
    if (
        not force
        and church.latitude is not None
        and church.longitude is not None
    ):
        result['status'] = 'already_located'
        return result

    if not church_location_query(church):
        result['status'] = 'no_address'
        return result

    cache_key = church_geocode_cache_key(church)
    if force:
        cache.delete(cache_key)
    else:
        cached = cache.get(cache_key)
        if cached == 'none':
            result['status'] = 'not_found'
            return result
        if cached is not None:
            coords = valid_member_coordinates(cached[0], cached[1]) \
                if isinstance(cached, (list, tuple)) and len(cached) == 2 \
                else None
            if coords and persist_church_geocode(church, coords[0], coords[1]):
                result.update({
                    'status': 'located',
                    'latitude': coords[0],
                    'longitude': coords[1],
                })
                return result

    try:
        coords = geocode_church_address(church)
    except Exception:
        return result

    if not coords:
        result['status'] = (
            'not_found' if cache.get(cache_key) == 'none' else 'error'
        )
        return result

    if persist_church_geocode(church, coords[0], coords[1]):
        result.update({
            'status': 'located',
            'latitude': coords[0],
            'longitude': coords[1],
        })
        return result
    return result


# Chaves permitidas em `AuditEvent.metadata`. Qualquer outra chave é
# descartada para impedir PII acidental (data-model.md §2.4).
AUDIT_METADATA_ALLOWED_KEYS = frozenset({
    'source',
    'reason_code',
    'channel',
    'count',
    # Link de carteirinha: apenas sinais operacionais, sem token nem PII.
    'link_type',
    'scope_type',
    'recipient_phone_masked',
    'attempts',
    'max_attempts',
    'member_id',
    'member_before',
    'member_after',
})


def _audit_metadata(metadata) -> dict:
    """Filtra os metadados pelas chaves pré-aprovadas."""
    if not isinstance(metadata, dict):
        return {}
    return {
        key: value
        for key, value in metadata.items()
        if key in AUDIT_METADATA_ALLOWED_KEYS
    }


def _audit_ip_address(request):
    if request is None:
        return None
    return request.META.get('REMOTE_ADDR') or None


def _audit_user_agent(request) -> str:
    if request is None:
        return ''
    return (request.META.get('HTTP_USER_AGENT') or '')[:255]


def record_audit_event(
    *,
    action,
    result,
    actor=None,
    church=None,
    entity_type='NONE',
    entity_id=None,
    role_before='',
    role_after='',
    requested_role='',
    method='',
    route='',
    status_code=None,
    metadata=None,
    request=None,
):
    """Registra um evento de auditoria sem nunca interromper a ação original.

    A gravação é append-only. Falhas de auditoria são logadas e engolidas:
    o usuário não pode perder a resposta por causa da trilha.
    """
    from core.logging import request_id_var, span_id_var, trace_id_var

    from .models import AuditEvent

    request_id = ''
    trace_id = ''
    span_id = ''
    if request is not None:
        request_id = getattr(request, 'request_id', '') or ''
        trace_id = getattr(request, 'trace_id', '') or ''
        span_id = getattr(request, 'span_id', '') or ''
    request_id = request_id or request_id_var.get()
    trace_id = trace_id or trace_id_var.get()
    span_id = span_id or span_id_var.get()

    actor_role = ''
    if actor is not None:
        actor_role = (
            actor.get_role_for(church) if church is not None else None
        ) or actor.active_role or ''

    try:
        return AuditEvent.objects.create(
            actor=actor,
            actor_ref=getattr(actor, 'pk', None),
            actor_role=actor_role or '',
            church=church,
            church_ref=getattr(church, 'pk', None),
            action=action,
            result=result,
            entity_type=entity_type,
            entity_id=entity_id,
            role_before=role_before or '',
            role_after=role_after or '',
            requested_role=requested_role or '',
            method=method or '',
            route=route or '',
            status_code=status_code,
            metadata=_audit_metadata(metadata),
            request_id=request_id[:64],
            trace_id=trace_id[:32],
            span_id=span_id[:16],
            ip_address=_audit_ip_address(request),
            user_agent=_audit_user_agent(request),
        )
    except Exception:  # noqa: BLE001
        logger.exception('Falha ao registrar evento de auditoria.')
        return None


# Papéis que um Administrador(a) Técnico(a) não pode conceder nem gerenciar.
PROTECTED_MEMBERSHIP_ROLES = frozenset({
    'PASTOR',
    'ADMIN_TECNICO',
})


def can_manage_church_users(actor, church) -> bool:
    """Quem gerencia usuários da igreja: Admin geral, Pastor local e Admin Técnico."""
    from .permissions import is_admin

    if is_admin(actor):
        return True
    if actor is None or not actor.is_authenticated or church is None:
        return False
    role = actor.get_role_for(church)
    return role in ('PASTOR', 'ADMIN_TECNICO')


def assignable_roles(actor, church) -> list[str]:
    """Papéis que o ator pode atribuir na igreja informada."""
    from .models import ChurchMembership
    from .permissions import is_admin

    if is_admin(actor):
        return list(ChurchMembership.Role.values)
    if actor is None or not actor.is_authenticated or church is None:
        return []
    role = actor.get_role_for(church)
    if role == ChurchMembership.Role.PASTOR:
        return list(ChurchMembership.Role.values)
    if role == ChurchMembership.Role.ADMIN_TECNICO:
        return [
            value
            for value in ChurchMembership.Role.values
            if value not in PROTECTED_MEMBERSHIP_ROLES
        ]
    return []


def can_assign_role(actor, church, role) -> bool:
    """Se o ator pode atribuir o papel solicitado na igreja."""
    return role in assignable_roles(actor, church)


def can_manage_membership(actor, membership) -> bool:
    """Regras por alvo: Admin Técnico não gerencia pastor, par nem a si."""
    from .permissions import is_admin

    if membership is None or not can_manage_church_users(
        actor, membership.church,
    ):
        return False
    if is_admin(actor):
        return True
    role = actor.get_role_for(membership.church)
    if role == 'PASTOR':
        return True
    if role != 'ADMIN_TECNICO':
        return False
    if membership.user_id == actor.id:
        return False
    return membership.role not in PROTECTED_MEMBERSHIP_ROLES


def can_manage_user_account(actor, church, target_user) -> bool:
    """Se o ator pode criar/alterar a conta alvo (inclui redefinir senha).

    Admin Técnico não age sobre staff/superuser nem sobre quem tem vínculo
    pastoral/técnico na igreja. Pastor local e Admin geral mantêm o
    comportamento atual.
    """
    from .models import ChurchMembership
    from .permissions import is_admin

    if not can_manage_church_users(actor, church):
        return False
    if is_admin(actor):
        return True
    role = actor.get_role_for(church)
    if role == 'PASTOR':
        return True
    if role != 'ADMIN_TECNICO':
        return False
    if target_user is None:
        return True
    if target_user.is_staff or target_user.is_superuser:
        return False
    return not ChurchMembership.objects.filter(
        user=target_user,
        church=church,
        role__in=PROTECTED_MEMBERSHIP_ROLES,
    ).exists()


# ---------------------------------------------------------------------------
# Permissões por módulo/ação (overrides por vínculo)
# ---------------------------------------------------------------------------

def get_membership_permissions(membership, *, actor=None):
    """Retorna catálogo com default/override/efetivo para o vínculo."""
    from .models import UserModulePermission
    from .permission_catalog import catalog, default_for_role
    from .permissions import is_admin

    role = membership.role
    # Admin geral não tem membership; aqui tratamos por papel do vínculo.
    overrides = {
        row.code: row.allowed
        for row in UserModulePermission.objects.filter(membership=membership).only('code', 'allowed')
    }
    items = []
    for item in catalog():
        code = item['code']
        default_allowed = default_for_role(code, role, is_admin=False)
        override = overrides.get(code)
        effective = default_allowed if override is None else bool(override)
        items.append({
            **item,
            'default_allowed': default_allowed,
            'override': override,
            'effective': effective,
        })
    return items


def effective_permissions_map(user, church):
    """Mapa {code: bool} efetivo para o usuário na igreja ativa."""
    from .models import ChurchMembership, UserModulePermission
    from .permission_catalog import ALL_CODES, default_for_role
    from .permissions import is_admin

    if user is None or not getattr(user, 'is_authenticated', False):
        return {code: False for code in ALL_CODES}
    if is_admin(user):
        return {code: True for code in ALL_CODES}
    if church is None:
        return {code: False for code in ALL_CODES}
    role = user.get_role_for(church)
    # se não há vínculo local, sem permissões
    if role is None:
        return {code: False for code in ALL_CODES}
    membership = ChurchMembership.objects.filter(user=user, church=church).first()
    overrides = {}
    if membership is not None:
        overrides = {
            row.code: row.allowed
            for row in UserModulePermission.objects.filter(membership=membership).only('code', 'allowed')
        }
    result = {}
    for code in ALL_CODES:
        default_allowed = default_for_role(code, role, is_admin=False)
        override = overrides.get(code)
        result[code] = default_allowed if override is None else bool(override)
    return result


def set_membership_permissions(membership, overrides, *, actor=None):
    """Aplica overrides. overrides é lista de {code, allowed}.

    Apenas códigos do catálogo são aceitos. Enviar allowed == default remove override.
    """
    from .models import UserModulePermission
    from .permission_catalog import ALL_CODES, default_for_role

    valid_codes = set(ALL_CODES)
    role = membership.role
    seen = set()
    for item in overrides:
        code = item.get('code')
        if code not in valid_codes or code in seen:
            continue
        seen.add(code)
        allowed = bool(item.get('allowed'))
        default_allowed = default_for_role(code, role, is_admin=False)
        if allowed == default_allowed:
            UserModulePermission.objects.filter(membership=membership, code=code).delete()
        else:
            UserModulePermission.objects.update_or_create(
                membership=membership,
                code=code,
                defaults={'allowed': allowed, 'updated_by': actor},
            )
    return get_membership_permissions(membership, actor=actor)


def user_has_capability(user, church, code: str) -> bool:
    """Checagem pontual (usa mapa efetivo)."""
    from .permission_catalog import default_for_role
    from .permissions import is_admin

    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    if is_admin(user):
        return True
    if church is None:
        return False
    role = user.get_role_for(church)
    if role is None:
        return False
    from .models import ChurchMembership, UserModulePermission
    membership = ChurchMembership.objects.filter(user=user, church=church).first()
    default_allowed = default_for_role(code, role, is_admin=False)
    if membership is None:
        return default_allowed
    override = UserModulePermission.objects.filter(membership=membership, code=code).values_list('allowed', flat=True).first()
    if override is None:
        return default_allowed
    return bool(override)
