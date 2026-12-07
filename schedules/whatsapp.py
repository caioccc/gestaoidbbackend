"""Links de WhatsApp (wa.me) para avisos de escala (F4).

Não envia mensagens automaticamente (evita depender de credenciais de API):
gera links "click-to-chat" prontos para o gestor disparar pelo WhatsApp Web
ou aplicativo, usando o telefone cadastrado do colaborador.
"""
from urllib.parse import quote

from django.utils import timezone

from accounts.services import normalize_whatsapp_phone


def build_schedule_message(schedule, allocation):
    activity = schedule.activity
    member = allocation.department_member.member
    start = activity.start_at
    if timezone.is_aware(start):
        start = timezone.localtime(start)
    when = start.strftime('%d/%m/%Y %H:%M')
    role = allocation.role.name if allocation.role_id else ''
    lines = [
        f'Olá {member.name if member else ""}, você está escalado(a).',
        f'Atividade: {activity.title}',
        f'Data: {when}',
    ]
    if activity.location:
        lines.append(f'Local: {activity.location}')
    if role:
        lines.append(f'Função: {role}')
    lines.append(f'Departamento: {schedule.department.name}')
    lines.append('Confirme sua presença no sistema. Deus abençoe!')
    return '\n'.join(lines)


def build_share_link(phone, message):
    digits = normalize_whatsapp_phone(phone or '')
    if not digits:
        return None
    return f'https://wa.me/{digits}?text={quote(message)}'


def schedule_whatsapp_links(schedule):
    links = []
    allocations = schedule.allocations.filter(
        superseded_by__isnull=True,
    ).select_related('department_member__member', 'role').order_by(
        'department_member__member__name',
    )
    for allocation in allocations:
        member = allocation.department_member.member
        phone = normalize_whatsapp_phone(
            getattr(member, 'phone', '') if member else '',
        )
        message = build_schedule_message(schedule, allocation)
        links.append({
            'allocation_id': allocation.id,
            'member_name': member.name if member else '',
            'phone': phone or '',
            'url': (
                f'https://wa.me/{phone}?text={quote(message)}'
                if phone
                else None
            ),
            'message': message,
        })
    return links
