"""Serviços de token, estado e auditoria do link de carteirinha.

A expiração é preguiçosa: o timestamp `expires_at` é comparado em cada
operação. Não há cron nem TTL de banco.
"""
import hashlib
import json
import logging
import secrets
import unicodedata
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from . import card_delivery
from .models import (
    AuditEvent,
    CardAccessLink,
    CardViewSession,
    Member,
    MemberRelative,
)

logger = logging.getLogger(__name__)

TOKEN_BYTES = 32
LEGACY_LINK_TYPE = CardAccessLink.LinkType.LEGACY
ACTIVE_STATES = CardAccessLink.ACTIVE_STATES

TITULAR = 'TITULAR'
CONJUGE = 'CONJUGE'
DEPENDENTE = 'DEPENDENTE'

ADULT_MAX_ATTEMPTS = 5
MINOR_MAX_ATTEMPTS = 3

PENDENCY_MESSAGES = {
    'MEMBER_INACTIVE': 'O cadastro do membro não está ativo.',
    'CHURCH_INACTIVE': 'A igreja não está ativa.',
    'CARD_EXPIRED': 'A validade da carteirinha da igreja está vencida.',
    'MISSING_DOB': 'O titular do link não tem data de nascimento cadastrada.',
    'MISSING_PHONE': 'O titular do link não tem telefone válido cadastrado.',
    'INVALID_PHONE': 'O telefone escolhido não pertence ao escopo do link.',
    'INVALID_GUARDIAN': 'O responsável escolhido não está autorizado para este menor.',
    'INVALID_RELATIVE': 'O parente escolhido não está disponível para este membro.',
    'INVALID_FLOW': 'Este fluxo de compartilhamento não está disponível para o membro.',
    'MISSING_GUARDIAN': 'O menor não tem responsável com telefone.',
    'GUARDIAN_ACK_REQUIRED': (
        'Confirme que o menor não tem responsável cadastrado antes de gerar o link.'
    ),
    'NO_SCOPE': 'Não há carteirinhas disponíveis para este link.',
}


class CardLinkError(Exception):
    """Erro de negócio do link, com pendências exibíveis ao staff."""

    def __init__(self, codes):
        if isinstance(codes, str):
            codes = [codes]
        self.codes = list(dict.fromkeys(codes))
        super().__init__(', '.join(self.codes))

    def pendencies(self):
        return [
            {'code': code, 'message': PENDENCY_MESSAGES.get(code, code)}
            for code in self.codes
        ]


@dataclass
class ScopeEntry:
    member: Member
    label: str


@dataclass
class FamilyScope:
    entries: list = field(default_factory=list)
    authorized_birth_dates: list = field(default_factory=list)
    guardian_relative_ids: list = field(default_factory=list)

    @property
    def includes_minor(self):
        return any(member_is_minor(entry.member) for entry in self.entries)

    def preview(self):
        from .services import cloudinary_url  # noqa: PLC0415

        return [
            {
                'member_id': entry.member.id,
                'name': entry.member.name,
                'label': entry.label,
                'is_minor': member_is_minor(entry.member),
                'photo': cloudinary_url(getattr(entry.member, 'photo', None)),
            }
            for entry in self.entries
        ]

    def members(self):
        return [entry.member for entry in self.entries]



def generate_token() -> str:
    """Gera um token aleatório de 256 bits em base64url."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    """Retorna o SHA-256 hexadecimal do token."""
    return hashlib.sha256((token or '').encode('utf-8')).hexdigest()


def normalize_recipient_phone(phone: str | None) -> str:
    """Normaliza o telefone para o formato usado no link (55DDDNÚMERO)."""
    if not phone:
        return ''
    from .services import normalize_whatsapp_phone  # noqa: PLC0415

    return normalize_whatsapp_phone(phone) or ''


def mask_phone(phone: str | None) -> str:
    """Mascara o telefone, mantendo no máximo os últimos quatro dígitos."""
    if not phone:
        return '***'
    from .services import normalize_whatsapp_phone  # noqa: PLC0415

    digits = normalize_whatsapp_phone(phone)
    if not digits:
        return '***'
    return f'***{digits[-4:]}'


def is_minor(birth_date, today=None) -> bool:
    """Indica se a data de nascimento é de menor de 18 anos na data dada."""
    if not birth_date:
        return False
    today = today or timezone.localdate()
    try:
        cutoff = today.replace(year=today.year - 18)
    except ValueError:  # 29 de fevereiro
        cutoff = today.replace(year=today.year - 18, month=2, day=28)
    return birth_date > cutoff


def _ttl_days() -> int:
    return int(getattr(settings, 'CARD_LINK_TTL_DAYS', 7))


def _revoke_active_links(church, recipient_phone: str, now) -> None:
    active = CardAccessLink.objects.filter(
        church=church,
        recipient_phone=recipient_phone,
        state__in=ACTIVE_STATES,
    )
    active_links = list(active.select_related('church'))
    if not active_links:
        return
    active_ids = [link.pk for link in active_links]
    CardViewSession.objects.filter(
        link_id__in=active_ids,
        state=CardViewSession.State.ACTIVE,
    ).update(
        state=CardViewSession.State.REVOKED,
        revoked_at=now,
    )
    active.update(
        state=CardAccessLink.State.REVOKED,
        revoked_at=now,
        revoke_reason='NEW_LINK',
    )
    for link in active_links:
        record_card_link_event(
            link,
            AuditEvent.Action.CARD_LINK_REVOKED,
            metadata={
                'scope_type': link.link_type,
                'reason_code': 'NEW_LINK',
            },
        )


def create_access_link(
    *,
    anchor_member,
    link_type,
    recipient_phone: str | None = '',
    guardian_relative=None,
    created_by=None,
    max_attempts: int = 5,
    include_family: bool = False,
    ttl_days: int | None = None,
):
    """Cria um link, revoga o anterior do mesmo telefone e devolve (link, token)."""
    resolved_type = CardAccessLink.LinkType(link_type)
    if resolved_type == LEGACY_LINK_TYPE:
        phone = None
    else:
        phone = normalize_recipient_phone(recipient_phone)
        if not phone:
            raise ValueError('Telefone do destinatário é obrigatório.')

    now = timezone.now()
    church = anchor_member.church
    if phone:
        _revoke_active_links(church, phone, now)

    token = generate_token()
    link = CardAccessLink.objects.create(
        church=church,
        anchor_member=anchor_member,
        guardian_relative=guardian_relative,
        link_type=resolved_type,
        include_family=include_family,
        recipient_phone=phone,
        token_hash=hash_token(token),
        state=CardAccessLink.State.ACTIVE,
        expires_at=now + timedelta(days=ttl_days or _ttl_days()),
        max_attempts=max_attempts,
        created_by=created_by,
    )
    return link, token


def get_link_by_token(token: str | None):
    """Busca o link pelo hash do token, sem nunca comparar o token em claro."""
    if not token:
        return None
    return (
        CardAccessLink.objects.select_related(
            'church', 'anchor_member', 'guardian_relative', 'session',
        )
        .filter(token_hash=hash_token(token))
        .first()
    )


def member_has_blocked_card_link(member) -> bool:
    """Indica se o membro tem um link bloqueado ainda sem substituto.

    Um link novo para o mesmo telefone resolve o alerta; por isso o bloqueado
    só conta enquanto não existir outro link mais recente para o telefone.
    """
    if member is None or member.pk is None:
        return False
    newer = CardAccessLink.objects.filter(
        church_id=OuterRef('church_id'),
        recipient_phone=OuterRef('recipient_phone'),
        created_at__gt=OuterRef('created_at'),
    )
    blocked = (
        CardAccessLink.objects.filter(
            anchor_member_id=member.pk,
            state=CardAccessLink.State.BLOCKED,
        )
        .annotate(has_newer=Exists(newer))
        .filter(Q(recipient_phone__isnull=True) | Q(has_newer=False))
    )
    return blocked.exists()


def mark_sent(link: CardAccessLink, when=None) -> CardAccessLink:
    """Registra o envio manual uma única vez."""
    when = when or timezone.now()
    if link.sent_at is None:
        link.sent_at = when
        link.save(update_fields=['sent_at'])
    if link.state in (CardAccessLink.State.ACTIVE, CardAccessLink.State.CONFIRMED):
        scope = scope_for_link(link)
        for entry in scope.entries:
            card_delivery.mark_delivery(
                entry.member,
                received=bool(link.confirmed_at),
                when=when,
            )
    return link


def revoke_link(
    link: CardAccessLink,
    reason: str = 'ADMIN',
    when=None,
) -> CardAccessLink:
    """Revoga o link e qualquer sessão ativa associada."""
    now = when or timezone.now()
    CardViewSession.objects.filter(link=link).update(
        state=CardViewSession.State.REVOKED,
        revoked_at=now,
    )
    link.state = CardAccessLink.State.REVOKED
    link.revoked_at = now
    link.revoke_reason = (reason or 'ADMIN')[:32]
    link.save(update_fields=['state', 'revoked_at', 'revoke_reason'])
    return link


def expire_link_if_needed(link: CardAccessLink, now=None) -> bool:
    """Marca como EXPIRADO um link ACTIVE cujo timestamp já passou."""
    now = now or timezone.now()
    if link.state == CardAccessLink.State.ACTIVE and link.expires_at <= now:
        link.state = CardAccessLink.State.EXPIRED
        link.save(update_fields=['state'])
        return True
    return False


def record_card_link_event(
    link: CardAccessLink,
    action: str,
    *,
    result=AuditEvent.Result.SUCCESS,
    request=None,
    metadata=None,
):
    """Registra auditoria do link sem token nem PII completa."""
    from .services import record_audit_event  # noqa: PLC0415

    payload = {
        'link_type': link.link_type,
        'recipient_phone_masked': mask_phone(link.recipient_phone or ''),
        'attempts': link.attempts,
        'max_attempts': link.max_attempts,
    }
    if metadata:
        payload.update(metadata)
    return record_audit_event(
        action=action,
        result=result,
        church=link.church,
        entity_type=AuditEvent.EntityType.CARD_LINK,
        entity_id=link.pk,
        metadata=payload,
        request=request,
    )


def log_card_link_event(event: str, result: str, duration_ms: float) -> None:
    """Emite um evento operacional sem token, nome, telefone ou CPF."""
    logger.info(
        'card_link_%s %s',
        event,
        json.dumps(
            {
                'event': f'card_link_{event}',
                'result': result,
                'duration_ms': duration_ms,
            },
            ensure_ascii=False,
        ),
    )


# ---------------------------------------------------------------------------
# Escopo família e opções do staff
# ---------------------------------------------------------------------------

def normalize_name(value) -> str:
    """Normaliza nomes para comparação sem acentos/caixa/espaços extras."""
    decomposed = unicodedata.normalize('NFKD', str(value or ''))
    text = ''.join(c for c in decomposed if not unicodedata.combining(c))
    return ' '.join(text.lower().strip().split())


def format_phone_display(phone) -> str:
    """Formata um telefone normalizado (55DDDNÚMERO) para exibição."""
    digits = normalize_recipient_phone(phone)
    if not digits or not digits.startswith('55'):
        return phone or ''
    local = digits[2:]
    if len(local) == 11:
        return f'({local[:2]}) {local[2:7]}-{local[7:]}'
    if len(local) == 10:
        return f'({local[:2]}) {local[2:6]}-{local[6:]}'
    return phone or ''


def member_is_minor(member) -> bool:
    return is_minor(getattr(member, 'birth_date', None))


def _minor_cutoff(today=None):
    today = today or timezone.localdate()
    try:
        return today.replace(year=today.year - 18)
    except ValueError:  # 29 de fevereiro
        return today.replace(year=today.year - 18, month=2, day=28)


def _phone(phone) -> str:
    return normalize_recipient_phone(phone)


def _active_member(member, church=None) -> bool:
    return bool(
        member
        and not getattr(member, 'is_sentinel', False)
        and member.status == Member.Status.ACTIVE
        and (church is None or member.church_id == church.id)
    )


def card_expired(church, today=None) -> bool:
    expiry = getattr(church, 'card_valid_until', None)
    return bool(expiry and expiry < (today or timezone.localdate()))


def _base_pendencies(member) -> list[str]:
    codes = []
    if member.status != Member.Status.ACTIVE:
        codes.append('MEMBER_INACTIVE')
    if member.church.status != 'ACTIVE':
        codes.append('CHURCH_INACTIVE')
    if card_expired(member.church):
        codes.append('CARD_EXPIRED')
    if not member.birth_date:
        codes.append('MISSING_DOB')
    return codes


def _relative_matches_member(relative, member) -> bool:
    return bool(
        relative
        and member
        and relative.birth_date
        and member.birth_date
        and relative.birth_date == member.birth_date
        and normalize_name(relative.name) == normalize_name(member.name)
    )


def _find_member_for_relative(church, relative):
    """Localiza o Member correspondente a um MemberRelative (nome + DOB)."""
    if relative is None or not relative.birth_date:
        return None
    target = normalize_name(relative.name)
    candidates = Member.objects.filter(
        church=church,
        status=Member.Status.ACTIVE,
        is_sentinel=False,
        birth_date=relative.birth_date,
    ).only('id', 'name', 'birth_date', 'phone', 'church_id', 'status')
    for candidate in candidates:
        if normalize_name(candidate.name) == target:
            return candidate
    return None


def _add_entry(entries, seen, member, label):
    if not _active_member(member) or member.id in seen:
        return
    seen.add(member.id)
    entries.append(ScopeEntry(member=member, label=label))


def spouses_of(member):
    """Cônjuges membros do mesmo registro familiar (CONJUGE em qualquer direção)."""
    found = {}
    relatives = MemberRelative.objects.filter(
        member=member,
        kinship=MemberRelative.Kinship.CONJUGE,
    )
    for relative in relatives:
        spouse = _find_member_for_relative(member.church, relative)
        if spouse and spouse.id != member.id:
            found[spouse.id] = spouse
    # Direção reversa: outro membro que lista a âncora como cônjuge.
    reverse = MemberRelative.objects.filter(
        member__church=member.church,
        kinship=MemberRelative.Kinship.CONJUGE,
        member__status=Member.Status.ACTIVE,
        member__is_sentinel=False,
    ).select_related('member')
    for relative in reverse:
        if relative.member_id == member.id:
            continue
        if _relative_matches_member(relative, member):
            found[relative.member_id] = relative.member
    return list(found.values())


def children_of(member):
    """Filhos/dependentes menores ativos ligados ao adulto por relacionamento."""
    cutoff = _minor_cutoff()
    found = {}
    # Direção âncora -> filho: MemberRelative FILHO do adulto.
    for relative in MemberRelative.objects.filter(
        member=member,
        kinship=MemberRelative.Kinship.FILHO,
    ):
        child = _find_member_for_relative(member.church, relative)
        if child and member_is_minor(child):
            found[child.id] = child
    # Direção filho -> adulto: PAI/MAE ou is_guardian no cadastro do menor.
    minors = Member.objects.filter(
        church=member.church,
        status=Member.Status.ACTIVE,
        is_sentinel=False,
        birth_date__gt=cutoff,
    ).prefetch_related('relatives')
    member_phone = _phone(member.phone)
    for minor in minors:
        for relative in minor.relatives.all():
            if relative.kinship in (
                MemberRelative.Kinship.PAI,
                MemberRelative.Kinship.MAE,
            ) or relative.is_guardian:
                if _relative_matches_member(relative, member):
                    found[minor.id] = minor
                    break
                if (
                    relative.is_guardian
                    and member_phone
                    and _phone(relative.phone) == member_phone
                ):
                    found[minor.id] = minor
                    break
    return list(found.values())


def adult_scope(member) -> FamilyScope:
    entries = []
    seen = set()
    _add_entry(entries, seen, member, TITULAR)
    for spouse in spouses_of(member):
        _add_entry(entries, seen, spouse, CONJUGE)
    for child in children_of(member):
        _add_entry(entries, seen, child, DEPENDENTE)
    authorized = []
    for entry in entries:
        if (
            entry.label in (TITULAR, CONJUGE)
            and entry.member.birth_date
            and not member_is_minor(entry.member)
        ):
            authorized.append(entry.member.birth_date)
    return FamilyScope(
        entries=entries,
        authorized_birth_dates=list(dict.fromkeys(authorized)),
    )


def adult_single_scope(member) -> FamilyScope:
    entries = []
    seen = set()
    _add_entry(entries, seen, member, TITULAR)
    return FamilyScope(
        entries=entries,
        authorized_birth_dates=[member.birth_date] if member.birth_date else [],
    )


def adult_phones(member):
    """Telefones elegíveis do adulto: o próprio e os de cônjuges membros."""
    options = []
    seen = set()
    own = _phone(member.phone)
    if own:
        seen.add(own)
        options.append({'phone': member.phone, 'normalized': own, 'label': 'Titular', 'member': member})
    for spouse in spouses_of(member):
        normalized = _phone(spouse.phone)
        if normalized and normalized not in seen:
            seen.add(normalized)
            options.append({'phone': spouse.phone, 'normalized': normalized, 'label': 'Cônjuge', 'member': spouse})
    return options


def guardian_groups(minor):
    """Agrupa responsáveis autorizados do menor pelo telefone normalizado."""
    groups = {}
    relatives = (
        MemberRelative.objects.filter(
            member=minor,
            is_guardian=True,
        )
        .select_related('linked_member')
        .order_by('name')
    )
    for relative in relatives:
        normalized = _phone(relative.phone)
        if not normalized:
            continue
        groups.setdefault(normalized, []).append(relative)
    return groups


def _first_linked_photo(relatives):
    """Primeira foto disponível entre os membros vinculados do grupo."""
    from .services import cloudinary_url  # noqa: PLC0415

    for relative in relatives:
        linked = relative.linked_member
        if linked and getattr(linked, 'photo', None):
            return cloudinary_url(linked.photo)
    return ''


def guardian_scope(minor, guardian_relatives) -> FamilyScope:
    """Carteirinha do menor enviada ao responsável: somente o menor.

    A confirmação usa sempre a data de nascimento do titular da carteirinha
    (o menor), como nos demais fluxos.
    """
    entries = []
    seen = set()
    guardian_ids = []
    for relative in guardian_relatives:
        guardian_ids.append(relative.id)
    _add_entry(entries, seen, minor, TITULAR)
    return FamilyScope(
        entries=entries,
        authorized_birth_dates=[minor.birth_date] if minor.birth_date else [],
        guardian_relative_ids=list(dict.fromkeys(guardian_ids)),
    )


def scope_for_link(link) -> FamilyScope:
    """Recalcula o escopo a partir do link, sem confiar em estado persistido."""
    anchor = link.anchor_member
    if not _active_member(anchor) or anchor.church.status != 'ACTIVE':
        return FamilyScope()
    if link.link_type == CardAccessLink.LinkType.ADULT:
        if getattr(link, 'include_family', False):
            return adult_scope(anchor)
        return adult_single_scope(anchor)
    if link.link_type == CardAccessLink.LinkType.MINOR_DIRECT:
        entries = []
        seen = set()
        _add_entry(entries, seen, anchor, TITULAR)
        return FamilyScope(
            entries=entries,
            authorized_birth_dates=[anchor.birth_date] if anchor.birth_date else [],
        )
    if link.link_type == CardAccessLink.LinkType.RELATIVE:
        return adult_single_scope(anchor)
    if link.link_type == CardAccessLink.LinkType.GUARDIAN:
        selected = link.guardian_relative
        if selected is None:
            return FamilyScope()
        group = guardian_groups(anchor).get(_phone(selected.phone), [])
        if not group:
            group = [selected]
        return guardian_scope(anchor, group)
    # LEGACY: somente o membro e a data de nascimento dele.
    entries = []
    seen = set()
    _add_entry(entries, seen, anchor, TITULAR)
    return FamilyScope(
        entries=entries,
        authorized_birth_dates=[anchor.birth_date] if anchor.birth_date else [],
    )


def _dedupe_pendencies(codes):
    return list(dict.fromkeys(codes))


def _active_link_recipient(link):
    """Nome e parentesco de quem recebeu o link, a partir do cadastro."""
    if link.guardian_relative_id and link.guardian_relative:
        return link.guardian_relative.name, link.guardian_relative.kinship
    if link.link_type == CardAccessLink.LinkType.ADULT and link.recipient_phone:
        for option in adult_phones(link.anchor_member):
            if option['normalized'] == link.recipient_phone:
                if option['member'].id != link.anchor_member_id:
                    return option['member'].name, MemberRelative.Kinship.CONJUGE
                return option['member'].name, None
    return link.anchor_member.name, None


def adult_relative_options(member, phones) -> list[dict]:
    """Parentes com telefone que podem receber a carteirinha do adulto."""
    from .services import cloudinary_url  # noqa: PLC0415

    known_phones = {
        option['normalized'] for option in phones if option.get('normalized')
    }
    options = []
    relatives = (
        MemberRelative.objects.filter(member=member)
        .select_related('linked_member')
        .order_by('name')
    )
    for relative in relatives:
        normalized = _phone(relative.phone)
        if normalized and normalized in known_phones:
            # Já aparece como telefone do titular/cônjuge.
            continue
        linked = relative.linked_member
        options.append({
            'relative_id': relative.id,
            'name': relative.name,
            'kinship': relative.kinship,
            'is_minor': is_minor(relative.birth_date),
            'phone': relative.phone,
            'normalized_phone': normalized,
            'photo': cloudinary_url(getattr(linked, 'photo', None)) if linked else '',
            'linked_member_id': relative.linked_member_id,
            'available': bool(normalized),
        })
    return options


def build_staff_options(member) -> dict:
    """Opções exibidas no modal de compartilhamento, sem token nem URL."""
    from .services import cloudinary_url  # noqa: PLC0415

    base_codes = _base_pendencies(member)
    is_minor_member = member_is_minor(member)
    data = {
        'member': {
            'id': member.id,
            'name': member.name,
            'is_minor': is_minor_member,
            'birth_date': member.birth_date.isoformat() if member.birth_date else None,
            'phone': member.phone,
            'photo': cloudinary_url(getattr(member, 'photo', None)),
        },
        'adult_options': None,
        'minor_options': None,
        'active_links': [],
        'pendencies': [],
    }
    pendencies = list(base_codes)
    if is_minor_member:
        direct_available = not base_codes and bool(_phone(member.phone))
        direct_scope = FamilyScope(
            entries=[ScopeEntry(member=member, label=TITULAR)],
            authorized_birth_dates=[member.birth_date] if member.birth_date else [],
        )
        groups = guardian_groups(member)
        guardian_options = []
        for normalized, relatives in groups.items():
            scope = guardian_scope(member, relatives)
            guardian_options.append({
                'relative_ids': [r.id for r in relatives],
                'names': [r.name for r in relatives],
                'kinships': [r.kinship for r in relatives],
                'phone': format_phone_display(normalized),
                'photo': _first_linked_photo(relatives),
                'scope_preview': scope.preview(),
                'max_attempts': MINOR_MAX_ATTEMPTS,
                'available': not base_codes,
            })
        if not direct_available and not _phone(member.phone):
            pendencies.append('MISSING_PHONE')
        if not guardian_options:
            pendencies.append('MISSING_GUARDIAN')
        data['minor_options'] = {
            'minor_direct': {
                'available': direct_available,
                'phone': member.phone if direct_available else '',
                'scope_preview': direct_scope.preview(),
                'max_attempts': MINOR_MAX_ATTEMPTS,
            },
            'guardians': guardian_options,
            'has_recipient': (
                direct_available
                or any(option['available'] for option in guardian_options)
            ),
        }
    else:
        phones = adult_phones(member)
        family_scope = adult_scope(member)
        single_scope = adult_single_scope(member)
        available = not base_codes and bool(phones)
        if not phones:
            pendencies.append('MISSING_PHONE')
        relative_options = adult_relative_options(member, phones)
        if base_codes:
            for option in relative_options:
                option['available'] = False
        data['adult_options'] = {
            'available': available,
            'phones': [
                {
                    'phone': option['phone'],
                    'label': option['label'],
                    'member_id': option['member'].id,
                    'photo': cloudinary_url(getattr(option['member'], 'photo', None)),
                }
                for option in phones
            ],
            'relative_options': relative_options,
            'scope_preview': single_scope.preview(),
            'family_scope_preview': family_scope.preview(),
            'family_available': len(family_scope.entries) > 1,
            'family_shared_dob': any(
                entry.label == CONJUGE
                and entry.member.birth_date
                and not member_is_minor(entry.member)
                for entry in family_scope.entries
            ),
            'max_attempts': ADULT_MAX_ATTEMPTS,
            'family_max_attempts': (
                MINOR_MAX_ATTEMPTS if family_scope.includes_minor else ADULT_MAX_ATTEMPTS
            ),
        }
    active_links = CardAccessLink.objects.filter(
        anchor_member=member,
        state__in=ACTIVE_STATES,
    ).select_related('anchor_member', 'guardian_relative').order_by('-created_at')
    data['active_links'] = []
    for link in active_links:
        recipient_name, recipient_kinship = _active_link_recipient(link)
        data['active_links'].append({
            'id': link.id,
            'link_type': link.link_type,
            'state': link.state,
            'card_owner_name': link.anchor_member.name,
            'recipient_name': recipient_name,
            'recipient_kinship': recipient_kinship,
            'recipient_phone': format_phone_display(link.recipient_phone or ''),
            'include_family': link.include_family,
            'created_at': link.created_at.isoformat(),
            'sent_at': link.sent_at.isoformat() if link.sent_at else None,
            'expires_at': link.expires_at.isoformat(),
        })
    data['pendencies'] = [
        {'code': code, 'message': PENDENCY_MESSAGES.get(code, code)}
        for code in _dedupe_pendencies(pendencies)
    ]
    return data


def _build_message(*, greeting, url, subject, confirmation, church_name):
    return '\n'.join([
        greeting,
        f'{subject} na {church_name}: {url}',
        f'Confirme com {confirmation}. Link válido por 7 dias. Não compartilhe.',
    ])


def create_staff_link(
    *,
    member,
    link_type,
    recipient_phone='',
    guardian_relative=None,
    relative=None,
    created_by=None,
    include_family=False,
    acknowledge_missing_guardian=False,
):
    """Cria o link staff, valida o fluxo e devolve payload com token único."""
    try:
        resolved_type = CardAccessLink.LinkType(link_type)
    except ValueError as exc:
        raise CardLinkError('INVALID_FLOW') from exc
    base_codes = _base_pendencies(member)
    if base_codes:
        raise CardLinkError(base_codes)

    family_scope = False
    greeting_name = None
    message_subject = ''
    confirmation_hint = ''
    if resolved_type == CardAccessLink.LinkType.ADULT:
        if member_is_minor(member):
            raise CardLinkError('INVALID_FLOW')
        selected = None
        normalized = _phone(recipient_phone)
        for option in adult_phones(member):
            if option['normalized'] == normalized:
                selected = option
                break
        if selected is None:
            raise CardLinkError('INVALID_PHONE')
        family_scope = bool(include_family)
        scope = adult_scope(member) if family_scope else adult_single_scope(member)
        if not scope.entries:
            raise CardLinkError('NO_SCOPE')
        family_scope = family_scope and len(scope.entries) > 1
        anchor_first = member.name.split(' ', 1)[0]
        greeting_name = selected['member'].name.split(' ', 1)[0]
        message_subject = (
            'Carteirinhas da família'
            if family_scope
            else f'Carteirinha de {anchor_first}'
        )
        confirmation_names = [anchor_first]
        if family_scope:
            confirmation_names.extend(
                entry.member.name.split(' ', 1)[0]
                for entry in scope.entries
                if (
                    entry.label == CONJUGE
                    and entry.member.birth_date
                    and not member_is_minor(entry.member)
                )
            )
        confirmation_hint = (
            'a data de nascimento de '
            + ' ou '.join(dict.fromkeys(confirmation_names))
        )
        guardian = None
        max_attempts = (
            MINOR_MAX_ATTEMPTS
            if family_scope and scope.includes_minor
            else ADULT_MAX_ATTEMPTS
        )
        phone = selected['normalized']
        recipient_label = greeting_name
    elif resolved_type == CardAccessLink.LinkType.MINOR_DIRECT:
        if not member_is_minor(member):
            raise CardLinkError('INVALID_FLOW')
        phone = _phone(member.phone)
        if not phone:
            raise CardLinkError('MISSING_PHONE')
        if not guardian_groups(member) and not acknowledge_missing_guardian:
            raise CardLinkError('GUARDIAN_ACK_REQUIRED')
        scope = FamilyScope(
            entries=[ScopeEntry(member=member, label=TITULAR)],
            authorized_birth_dates=[member.birth_date] if member.birth_date else [],
        )
        guardian = None
        max_attempts = MINOR_MAX_ATTEMPTS
        recipient_label = member.name.split(' ', 1)[0]
        message_subject = 'Sua carteirinha'
        confirmation_hint = 'sua data de nascimento'
    elif resolved_type == CardAccessLink.LinkType.GUARDIAN:
        if not member_is_minor(member):
            raise CardLinkError('INVALID_FLOW')
        if (
            guardian_relative is None
            or guardian_relative.member_id != member.id
            or not guardian_relative.is_guardian
            or not _phone(guardian_relative.phone)
        ):
            raise CardLinkError('INVALID_GUARDIAN')
        group = guardian_groups(member).get(_phone(guardian_relative.phone), [])
        if not group:
            group = [guardian_relative]
        scope = guardian_scope(member, group)
        if not scope.entries:
            raise CardLinkError('NO_SCOPE')
        phone = _phone(guardian_relative.phone)
        family_scope = False
        guardian = guardian_relative
        max_attempts = MINOR_MAX_ATTEMPTS
        recipient_label = guardian_relative.name.split(' ', 1)[0]
        minor_first = member.name.split(' ', 1)[0]
        message_subject = f'Carteirinha de {minor_first}'
        confirmation_hint = f'a data de nascimento de {minor_first}'
        if len(group) > 1:
            greeting_name = None
        else:
            greeting_name = guardian_relative.name.split(' ', 1)[0]
    elif resolved_type == CardAccessLink.LinkType.RELATIVE:
        if member_is_minor(member):
            raise CardLinkError('INVALID_FLOW')
        if (
            relative is None
            or relative.member_id != member.id
            or not _phone(relative.phone)
        ):
            raise CardLinkError('INVALID_RELATIVE')
        scope = adult_single_scope(member)
        guardian = relative
        phone = _phone(relative.phone)
        max_attempts = ADULT_MAX_ATTEMPTS
        recipient_label = relative.name.split(' ', 1)[0]
        member_first = member.name.split(' ', 1)[0]
        greeting_name = recipient_label
        message_subject = f'Carteirinha de {member_first}'
        confirmation_hint = f'a data de nascimento de {member_first}'
    else:
        raise CardLinkError('INVALID_FLOW')

    link, token = create_access_link(
        anchor_member=member,
        link_type=resolved_type,
        recipient_phone=phone,
        guardian_relative=guardian,
        created_by=created_by,
        max_attempts=max_attempts,
        include_family=family_scope and resolved_type == CardAccessLink.LinkType.ADULT,
    )
    card_delivery.reset_delivery_cycle(
        [entry.member.pk for entry in scope.entries if entry.member.pk]
    )
    record_card_link_event(
        link,
        AuditEvent.Action.CARD_LINK_CREATED,
        metadata={
            'scope_type': resolved_type,
            'link_type': link.link_type,
        },
    )
    url = f"{settings.FRONTEND_URL.rstrip('/')}/cartao/{token}"
    greeting = (
        f'Olá, {greeting_name}!'
        if greeting_name
        else 'Olá!'
    )
    message = _build_message(
        greeting=greeting,
        url=url,
        subject=message_subject,
        confirmation=confirmation_hint,
        church_name=member.church.name,
    )
    return {
        'id': link.id,
        'link_type': link.link_type,
        'state': link.state,
        'url': url,
        'whatsapp_url': f'https://wa.me/{phone}?text={quote(message)}',
        'message_text': message,
        'recipient_phone': format_phone_display(phone),
        'recipient_label': recipient_label,
        'scope_preview': scope.preview(),
        'max_attempts': max_attempts,
        'expires_at': link.expires_at.isoformat(),
    }


def _format_card_date(value):
    return value.strftime('%d/%m/%Y') if value else None


def _card_member_payload(member):
    from .services import cloudinary_url  # noqa: PLC0415

    return {
        'name': member.name,
        'photo': cloudinary_url(getattr(member, 'photo', None)),
        'photo_position_x': member.photo_position_x,
        'photo_position_y': member.photo_position_y,
        'birth_date': _format_card_date(member.birth_date),
        'baptism_date': _format_card_date(member.baptism_date),
        'cpf': member.cpf or '',
        'marital_status': member.marital_status or '',
        'marital_status_display': member.get_marital_status_display() or '',
        'card_number': member.card_number or '',
        'phone': member.phone or '',
        'street': member.street or '',
        'number': member.number or '',
        'neighborhood': member.neighborhood or '',
        'city': member.city or '',
        'state': member.state or '',
        'qr_hash': member.qr_hash or '',
    }


def build_card_payload(link, session):
    """Payload do cartão confirmado; nunca inclui token/public_hash/email/notas."""
    scope = scope_for_link(link)
    if not scope.entries:
        return None
    church = link.church
    return {
        'session': {'expires_at': session.expires_at.isoformat()},
        'church': {
            'name': church.name,
            'city': church.city or '',
            'state': church.state or '',
            'phone': church.phone or '',
            'cnpj': church.cnpj or '',
            'street': church.street or '',
            'number': church.number or '',
            'neighborhood': church.neighborhood or '',
            'card_primary_color': church.card_primary_color or '',
            'card_secondary_color': church.card_secondary_color or '',
            'card_valid_until': _format_card_date(church.card_valid_until),
            'card_front_phrase': church.card_front_phrase or '',
            'card_back_phrase': church.card_back_phrase or '',
            'card_theme': getattr(church, 'card_theme', 'CLASSIC') or 'CLASSIC',
        },
        'cards': [
            {
                'label': entry.label,
                'member': _card_member_payload(entry.member),
            }
            for entry in scope.entries
        ],
    }


def confirm_link(link, birth_date, request=None):
    """Confirma a data do titular; devolve (session_token, payload, erro)."""
    if link.state != CardAccessLink.State.ACTIVE:
        return None, None, 'INVALID'
    scope = scope_for_link(link)
    if not scope.entries:
        return None, None, 'INVALID'
    if scope.includes_minor and link.max_attempts > MINOR_MAX_ATTEMPTS:
        # O escopo pode ter ganhado um menor depois da geração do link.
        link.max_attempts = MINOR_MAX_ATTEMPTS
    if birth_date not in scope.authorized_birth_dates:
        link.attempts += 1
        if link.attempts >= link.max_attempts:
            link.state = CardAccessLink.State.BLOCKED
            link.blocked_at = timezone.now()
            link.save(update_fields=['attempts', 'max_attempts', 'state', 'blocked_at'])
            record_card_link_event(
                link,
                AuditEvent.Action.CARD_LINK_CONFIRMATION_FAILED,
                result=AuditEvent.Result.DENIED,
                request=request,
                metadata={
                    'scope_type': link.link_type,
                    'attempts': link.attempts,
                    'max_attempts': link.max_attempts,
                },
            )
            record_card_link_event(
                link,
                AuditEvent.Action.CARD_LINK_BLOCKED,
                result=AuditEvent.Result.DENIED,
                request=request,
                metadata={
                    'scope_type': link.link_type,
                    'attempts': link.attempts,
                    'max_attempts': link.max_attempts,
                },
            )
        else:
            link.save(update_fields=['attempts', 'max_attempts'])
            record_card_link_event(
                link,
                AuditEvent.Action.CARD_LINK_CONFIRMATION_FAILED,
                result=AuditEvent.Result.DENIED,
                request=request,
                metadata={
                    'scope_type': link.link_type,
                    'attempts': link.attempts,
                    'max_attempts': link.max_attempts,
                },
            )
        return None, None, 'WRONG'

    now = timezone.now()
    session_token = generate_token()
    CardViewSession.objects.filter(link=link).delete()
    session = CardViewSession.objects.create(
        link=link,
        token_hash=hash_token(session_token),
        state=CardViewSession.State.ACTIVE,
        expires_at=now + timedelta(hours=int(
            getattr(settings, 'CARD_LINK_SESSION_HOURS', 24)
        )),
    )
    link.state = CardAccessLink.State.CONFIRMED
    link.confirmed_at = now
    link.save(update_fields=['state', 'confirmed_at'])
    for entry in scope.entries:
        card_delivery.mark_delivery(entry.member, received=True, when=now)
    record_card_link_event(
        link,
        AuditEvent.Action.CARD_LINK_CONFIRMED,
        request=request,
        metadata={
            'scope_type': link.link_type,
            'attempts': link.attempts,
            'max_attempts': link.max_attempts,
        },
    )
    return session_token, build_card_payload(link, session), None


def consume_session(session, *, reason='SESSION_EXPIRED', request=None):
    """Encerra a sessão e consome o link, materializando o estado terminal."""
    now = timezone.now()
    link = session.link
    session.state = CardViewSession.State.EXPIRED
    session.revoked_at = now
    session.save(update_fields=['state', 'revoked_at'])
    if link.state == CardAccessLink.State.CONFIRMED:
        link.state = CardAccessLink.State.CONSUMED
        link.consumed_at = now
        link.save(update_fields=['state', 'consumed_at'])
    record_card_link_event(
        link,
        AuditEvent.Action.CARD_LINK_EXPIRED,
        request=request,
        metadata={
            'scope_type': link.link_type,
            'reason_code': reason,
        },
    )
    return True


