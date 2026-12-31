"""Catálogo canônico de permissões por módulo/ação.

Cada código é estável e usado para overrides por usuário (membership).
`default_roles` define o comportamento padrão do perfil; ausência de override
usa esse default. Admin (is_staff/superuser) sempre tem acesso.
"""

from __future__ import annotations

# (code, module_key, module_label, action_label)
PERMISSION_DEFS = [
    # Usuários
    ('users.view', 'users', 'Usuários', 'Visualizar'),
    ('users.manage', 'users', 'Usuários', 'Gerenciar / alterar papéis'),
    ('users.permissions', 'users', 'Usuários', 'Configurar permissões'),

    # Membros / Secretaria
    ('members.view', 'members', 'Membros', 'Visualizar'),
    ('members.manage', 'members', 'Membros', 'Criar/editar/excluir'),

    ('secretary.view', 'secretary', 'Secretaria', 'Visualizar (cultos, atas, patrimônio, etc.)'),
    ('secretary.manage', 'secretary', 'Secretaria', 'Gerenciar (cultos, atas, patrimônio, etc.)'),

    # Financeiro
    ('finance.view', 'finance', 'Financeiro', 'Visualizar'),
    ('finance.manage', 'finance', 'Financeiro', 'Lançar/editar/excluir'),

    # Calendário / Eventos
    ('calendar.view', 'calendar', 'Calendário', 'Visualizar'),
    ('calendar.manage', 'calendar', 'Calendário', 'Gerenciar eventos'),
    ('events.manage', 'events', 'Eventos & Check-in', 'Gerenciar'),

    # Grupos de Crescimento
    ('growth_groups.view', 'growth_groups', 'Grupos de Crescimento', 'Visualizar'),
    ('growth_groups.manage', 'growth_groups', 'Grupos de Crescimento', 'Gerenciar'),

    # Visitação / Intercessão
    ('visitation.view', 'visitation', 'Visitação', 'Visualizar'),
    ('visitation.manage', 'visitation', 'Visitação', 'Gerenciar'),
    ('prayer.view', 'prayer', 'Pedidos de Oração', 'Visualizar'),
    ('prayer.manage', 'prayer', 'Pedidos de Oração', 'Gerenciar'),

    # Música
    ('music.view', 'music', 'Louvor & Música', 'Visualizar'),
    ('music.manage', 'music', 'Louvor & Música', 'Gerenciar repertório/setlists'),

    # Biblioteca
    ('library.view', 'library', 'Biblioteca', 'Visualizar acervo'),
    ('library.manage', 'library', 'Biblioteca', 'Gerenciar acervo e empréstimos'),

    # CFO / EBD
    ('cfo.access', 'cfo', 'CFO', 'Acessar módulo'),
    ('cfo.manage', 'cfo', 'CFO', 'Gerenciar equipe/turmas'),
    ('ebd.access', 'ebd', 'EBD', 'Acessar / lecionar'),

    # Igrejas / Configurações
    ('church.profile.manage', 'church', 'Igreja', 'Editar perfil/configurações'),
    ('church.congregations.manage', 'church', 'Igreja', 'Gerenciar congregações/aprovações'),
]

ALL_CODES = [code for code, *_ in PERMISSION_DEFS]

MODULE_ORDER = [
    'users', 'members', 'secretary', 'finance', 'calendar', 'events',
    'growth_groups', 'visitation', 'prayer', 'music', 'library', 'cfo', 'ebd',
    'church',
]

# Papéis (ChurchMembership.Role) com acesso por padrão. None = não se aplica.
# ADMIN (is_staff) é tratado separadamente (sempre permitido).
DEFAULTS: dict[str, set[str]] = {
    'users.view': {'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA'},
    'users.manage': {'PASTOR', 'ADMIN_TECNICO'},
    'users.permissions': {'PASTOR', 'ADMIN_TECNICO'},

    'members.view': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'INTERCESSAO',
        'LIDER',
    },
    'members.manage': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'INTERCESSAO',
        'LIDER',
    },

    'secretary.view': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'LIDER',
    },
    'secretary.manage': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER',
    },

    'finance.view': {'PASTOR', 'ADMIN_TECNICO', 'TESOUREIRO'},
    'finance.manage': {'PASTOR', 'ADMIN_TECNICO', 'TESOUREIRO'},

    'calendar.view': {
        'MEMBRO', 'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO',
        'INTERCESSAO', 'LOUVOR', 'MUSICO', 'PROFESSOR_EBD', 'PROFESSOR_CFO',
        'LIDER_CFO', 'LIDER_GERAL_GC', 'LIDER_GC', 'LIDER',
    },
    'calendar.manage': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'LIDER',
    },
    'events.manage': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'LIDER',
    },

    'growth_groups.view': {
        'MEMBRO', 'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO',
        'INTERCESSAO', 'PROFESSOR_EBD', 'LIDER_GERAL_GC', 'LIDER_GC', 'LIDER',
    },
    'growth_groups.manage': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO',
        'LIDER_GERAL_GC', 'LIDER',
    },

    'visitation.view': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'INTERCESSAO', 'LIDER',
    },
    'visitation.manage': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'INTERCESSAO', 'LIDER',
    },
    'prayer.view': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'INTERCESSAO', 'LIDER',
    },
    'prayer.manage': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'INTERCESSAO', 'LIDER',
    },

    'music.view': {'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LOUVOR', 'MUSICO'},
    'music.manage': {'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LOUVOR'},

    'cfo.access': {'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_CFO', 'PROFESSOR_CFO'},
    'cfo.manage': {'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'LIDER_CFO'},
    'ebd.access': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'PROFESSOR_EBD', 'LIDER',
    },

    'library.view': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'LIDER',
    },
    'library.manage': {
        'PASTOR', 'ADMIN_TECNICO', 'SECRETARIA', 'TESOUREIRO', 'LIDER',
    },

    'church.profile.manage': {'PASTOR', 'ADMIN_TECNICO'},
    'church.congregations.manage': {'PASTOR'},
}


def default_for_role(code: str, role: str | None, *, is_admin: bool = False) -> bool:
    if is_admin:
        return True
    if not role:
        return False
    allowed = DEFAULTS.get(code)
    if allowed is None:
        return False
    return role in allowed


def catalog():
    return [
        {
            'code': code,
            'module': module,
            'module_label': module_label,
            'action_label': action_label,
        }
        for code, module, module_label, action_label in PERMISSION_DEFS
    ]
