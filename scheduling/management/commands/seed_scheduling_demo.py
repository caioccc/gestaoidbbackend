"""Cria dados 100% anonimizados para validar a fundação de escalas.

Cenários do quickstart: cultos e evento vindos do calendário, atividade sem
escala e o departamento piloto Mídia com equipes, funções e participações.
Nenhum nome, telefone, e-mail ou documento real de fiel é usado.

Uso:
    python manage.py seed_scheduling_demo
    python manage.py seed_scheduling_demo --church-id 1 --month 2026-12
"""
from datetime import date, time
from pathlib import Path

from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Church, ChurchMembership, Member, User
from finance.models import CalendarEvent
from scheduling.models import (
    Activity,
    ActivityOrderItem,
    ActivityPosition,
    ActivityServiceRole,
    Collaborator,
    CollaboratorFunction,
    Department,
    DepartmentFunction,
    Participation,
    Scale,
    ScaleSection,
    SchedulingSettings,
    Sector,
    Team,
    TeamRole,
)

DEMO_CHURCH_NAME = 'Igreja Demonstração Fictícia'
DEMO_DEPARTMENT_NAME = 'Mídia'
DEMO_LOGO_NAME = 'idbcen-demo-logo.png'
DEMO_LOGO_PATH = (
    Path(__file__).resolve().parent / 'fixtures' / DEMO_LOGO_NAME
)
DEMO_MEMBER_NAMES = (
    'Pessoa Fictícia 1',
    'Pessoa Fictícia 2',
    'Pessoa Fictícia 3',
    'Pessoa Fictícia 4',
    'Pessoa Fictícia 5',
    'Pessoa Fictícia 6',
    'Pessoa Fictícia 7',
    'Pessoa Fictícia 8',
)

# Departamentos fictícios que orquestram o primeiro culto do seed. Dão à
# visão mensal a leitura de exceção por departamento, com estados variados.
DEMO_ORCHESTRATION = (
    ('Louvor', '#7048e8', 'Vocal', 2, ('CONFIRMED', 'CONFIRMED')),
    ('Recepção', '#e8590c', 'Portaria', 2, ('CONFIRMED', 'PENDING')),
    ('Som', '#0c8599', 'Mesa', 2, ('CONFIRMED', 'PENDING')),
)


class Command(BaseCommand):
    help = (
        'Cria igreja, departamento piloto, atividades e participações '
        'totalmente fictícios para o quickstart de escalas.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--church-id',
            type=int,
            default=None,
            help='Igreja existente; sem ele, cria/reutiliza uma fictícia.',
        )
        parser.add_argument(
            '--month',
            default=None,
            help='Mês das atividades em YYYY-MM (padrão: mês atual).',
        )

    def handle(self, *args, **options):
        church = self._resolve_church(options['church_id'])
        month = self._resolve_month(options['month'])

        with transaction.atomic():
            self._seed(church, month)

        self.stdout.write(self.style.SUCCESS(
            f'Dados fictícios de escalas prontos para {church.name} '
            f'({month:%m/%Y}).',
        ))

    def _resolve_church(self, church_id):
        if church_id is not None:
            church = Church.objects.filter(pk=church_id).first()
            if church is None:
                raise CommandError('Igreja não encontrada.')
            return church

        church, _ = Church.objects.get_or_create(
            name=DEMO_CHURCH_NAME,
            defaults={
                'church_type': Church.ChurchType.INDEPENDENT,
                'status': 'ACTIVE',
                'is_approved': True,
                'city': 'Campina Grande',
                'state': 'PB',
            },
        )
        return church

    def _resolve_month(self, month):
        if not month:
            return timezone.localdate().replace(day=1)
        try:
            year_text, month_text = month.split('-', 1)
            return date(int(year_text), int(month_text), 1)
        except (TypeError, ValueError) as exc:
            raise CommandError('Use o formato YYYY-MM para --month.') from exc

    def _seed(self, church, month):
        settings = SchedulingSettings.for_church(church)
        self._seed_settings(settings)
        self._seed_logo(church)
        department = self._seed_department(church)
        members = self._seed_members(church)
        collaborators = self._seed_collaborators(department, members)
        activities = self._seed_activities(church, month)
        self._seed_scale(activities[0], department, collaborators)
        self._seed_orchestration(activities[0], church, members)
        self._seed_service_roles(activities, department, members)
        self._seed_worship_order(activities[0], church)

    def _seed_settings(self, settings):
        """Preenche só o que estiver vazio, sem sobrescrever configuração real."""
        demo_values = {
            'verse': (
                'Este é um versículo fictício, apenas para demonstração.'
            ),
            'verse_reference': 'Demonstração 1:1',
            'verse_translation': 'Tradução Fictícia',
            'footer_message': (
                'Demonstração interna com dados fictícios; '
                'nenhuma pessoa real.'
            ),
            'contact_text': 'Secretaria Fictícia · contato de demonstração',
        }
        changed = []
        for field, value in demo_values.items():
            if not getattr(settings, field):
                setattr(settings, field, value)
                changed.append(field)
        if changed:
            settings.save(update_fields=[*changed, 'updated_at'])

    def _seed_logo(self, church):
        """Anexa a logo fictícia só quando a igreja ainda não tem uma."""
        if church.logo or not DEMO_LOGO_PATH.exists():
            return
        with DEMO_LOGO_PATH.open('rb') as handle:
            church.logo.save(DEMO_LOGO_NAME, File(handle), save=True)

    def _seed_service_roles(self, activities, department, members):
        """Demonstra os três modos de alvo de uma função de culto.

        - Culto da Manhã: dirigente por departamento (Mídia) com pessoa
          assignada para estar à frente;
        - Culto da Noite: dirigente por departamento (Mocidade) sem pessoa;
        - Conferência: dirigente por pessoa, sem departamento.
        """
        church = activities[0].church
        missions, _ = Department.objects.get_or_create(
            church=church, name='Missões', defaults={'color': '#f08c00'},
        )
        mocidade, _ = Department.objects.get_or_create(
            church=church, name='Mocidade', defaults={'color': '#1098ad'},
        )
        # Ofertório com alvo configurável (exemplo do redesign): Grupo ·
        # Diáconos. Diaconia não é departamento fixo; o grupo fictício fica
        # em Recepção apenas para dar um alvo de demonstração.
        recepcao, _ = Department.objects.get_or_create(
            church=church, name='Recepção', defaults={'color': '#e8590c'},
        )
        diaconos, _ = Team.objects.get_or_create(
            department=recepcao, name='Diáconos',
        )

        def upsert(activity, name, target, sort_order=0):
            ActivityServiceRole.objects.update_or_create(
                activity=activity,
                name=name,
                defaults={
                    'sort_order': sort_order,
                    'member': None,
                    'team': None,
                    'department': None,
                    'assigned_member': None,
                    'manual_name': '',
                    'notes': '',
                    'in_worship_order': (
                        name.strip().lower()
                        not in ('dirigente', 'dirigente do culto')
                    ),
                    **target,
                },
            )

        morning = activities[0]
        upsert(
            morning,
            'Dirigente',
            {
                'department': department,
                'assigned_member': members[0],
            },
        )
        upsert(
            morning,
            'Preletor',
            {'manual_name': 'Pessoa Visitante Fictícia'},
            sort_order=1,
        )
        upsert(
            morning,
            'Ofertório',
            {
                'team': diaconos,
                'assigned_member': members[7],
                'notes': 'palavra no ofertório',
            },
            sort_order=2,
        )

        if len(activities) > 1:
            upsert(
                activities[1],
                'Dirigente',
                {'department': mocidade},
            )
        if len(activities) > 2:
            upsert(
                activities[2],
                'Dirigente',
                {'member': members[1]},
            )

    def _seed_department(self, church):
        sector, _ = Sector.objects.get_or_create(
            church=church, name='Comunicação',
        )
        department, _ = Department.objects.get_or_create(
            church=church,
            name=DEMO_DEPARTMENT_NAME,
            defaults={'sector': sector, 'color': '#228be6'},
        )
        camera, _ = Team.objects.get_or_create(
            department=department, name='Câmera',
        )
        transmission, _ = Team.objects.get_or_create(
            department=department, name='Transmissão',
        )
        photography, _ = DepartmentFunction.objects.get_or_create(
            department=department,
            name='Fotografia',
            defaults={'team': camera, 'sort_order': 1},
        )
        sound, _ = DepartmentFunction.objects.get_or_create(
            department=department,
            name='Operador de Som',
            defaults={'team': transmission, 'sort_order': 2},
        )
        transmission_function, _ = DepartmentFunction.objects.get_or_create(
            department=department,
            name='Transmissão',
            defaults={'team': transmission, 'sort_order': 3},
        )
        DepartmentFunction.objects.get_or_create(
            department=department,
            name='Direção',
            defaults={'sort_order': 0},
        )
        self._primary_functions = (
            photography, transmission_function, sound,
        )
        return department

    def _seed_members(self, church):
        members = []
        for index, name in enumerate(DEMO_MEMBER_NAMES, start=1):
            member = Member.objects.filter(church=church, name=name).first()
            if member is None:
                member = Member.objects.create(
                    church=church,
                    name=name,
                    phone=f'(83) 90000-000{index}',
                    email=f'pessoa{index}@exemplo.invalid',
                    status=Member.Status.ACTIVE,
                    lifecycle_stage=Member.LifecycleStage.ACTIVE,
                )
            members.append(member)
        return members

    def _seed_collaborators(self, department, members):
        collaborators = []
        for index, member in enumerate(members):
            collaborator, _ = Collaborator.objects.get_or_create(
                department=department,
                member=member,
                defaults={'source': Collaborator.Source.MEMBER},
            )
            for function in getattr(self, '_primary_functions', ())[:1]:
                CollaboratorFunction.objects.get_or_create(
                    collaborator=collaborator,
                    function=function,
                    defaults={'is_primary': index == 0},
                )
            collaborators.append(collaborator)

        manual, _ = Collaborator.objects.get_or_create(
            department=department,
            manual_name='Visitante Fictício',
            defaults={
                'source': Collaborator.Source.MANUAL,
                'manual_phone': '(83) 90000-0099',
            },
        )
        collaborators.append(manual)
        return collaborators

    def _seed_activities(self, church, month):
        calendar_specs = (
            (
                'Culto da Manhã', 7, time(9, 0),
                CalendarEvent.Category.CULTO, True,
            ),
            (
                'Culto da Noite', 14, time(18, 30),
                CalendarEvent.Category.CULTO, False,
            ),
            (
                'Conferência Fictícia',
                21,
                time(19, 0),
                CalendarEvent.Category.EVENT,
                False,
            ),
        )
        activities = []
        for title, day, start_time, category, requires_scale in calendar_specs:
            event, _ = CalendarEvent.objects.get_or_create(
                church=church,
                title=title,
                date=date(month.year, month.month, day),
                audience=CalendarEvent.Audience.GENERAL,
                defaults={
                    'category': category,
                    'start_time': start_time,
                    'end_time': time(start_time.hour + 2, start_time.minute),
                },
            )
            activity, _ = Activity.objects.get_or_create(
                calendar_event=event,
                occurrence_date=event.date,
                defaults={
                    'church': church,
                    'source': Activity.Source.CALENDAR,
                    'title': title,
                    'category': category,
                    'start_time': start_time,
                    'end_time': event.end_time,
                    'location': 'Templo Fictício',
                    'requires_scale': requires_scale,
                },
            )
            activities.append(activity)

        avulsa_specs = (
            ('Ensaio do Coral Fictício', 10, False),
            ('Reunião de Líderes Fictícios', 17, False),
        )
        for title, day, requires_scale in avulsa_specs:
            activity, _ = Activity.objects.get_or_create(
                church=church,
                occurrence_date=date(month.year, month.month, day),
                title=title,
                source=Activity.Source.AVULSA,
                defaults={
                    'requires_scale': requires_scale,
                    'start_time': time(19, 30),
                    'end_time': time(21, 0),
                },
            )
            activities.append(activity)
        return activities

    def _seed_orchestration(self, activity, church, members):
        """Adiciona outros departamentos ao culto, com estados variados.

        A Mídia já vem do cenário principal. Louvor entra pronto, Recepção
        com vaga aberta e Som aguardando confirmação, para a visão mensal
        exercitar a orquestração de vários departamentos no mesmo culto.
        """
        scale, _ = Scale.objects.get_or_create(activity=activity)
        member_index = 3
        for name, color, function_name, required_count, statuses in (
            DEMO_ORCHESTRATION
        ):
            department, _ = Department.objects.get_or_create(
                church=church,
                name=name,
                defaults={'color': color},
            )
            function = DepartmentFunction.objects.filter(
                department=department, name=function_name,
            ).order_by('id').first()
            if function is None:
                function = DepartmentFunction.objects.create(
                    department=department,
                    name=function_name,
                            sort_order=1,
                )
            if name == 'Louvor':
                self._seed_worship_groups(
                    department, function, members,
                )
                self._seed_worship_group_positions(
                    activity, scale, department, members,
                )
                continue
            section, _ = ScaleSection.objects.get_or_create(
                scale=scale, department=department,
            )
            position, _ = ActivityPosition.objects.get_or_create(
                activity=activity,
                department=department,
                function=function,
                defaults={'required_count': required_count},
            )
            if position.required_count != required_count:
                position.required_count = required_count
                position.save(update_fields=['required_count', 'updated_at'])
            for status in statuses:
                member = members[member_index % len(members)]
                member_index += 1
                collaborator, _ = Collaborator.objects.get_or_create(
                    department=department,
                    member=member,
                    defaults={'source': Collaborator.Source.MEMBER},
                )
                Participation.objects.get_or_create(
                    scale=scale,
                    collaborator=collaborator,
                    defaults={
                        'scale_section': section,
                        'position': position,
                        'status': status,
                        'source': Participation.Source.APP,
                        'confirmed_at': (
                            timezone.now()
                            if status == Participation.Status.CONFIRMED
                            else None
                        ),
                    },
                )

    def _seed_worship_group_positions(
        self, activity, scale, department, members,
    ):
        """Vaga por grupo do Louvor com pessoa do próprio grupo.

        Cada grupo tem a sua função Vocal e a sua vaga na atividade, para que
        a liderança de grupo enxergue e edite só o seu grupo na escala.
        """
        section, _ = ScaleSection.objects.get_or_create(
            scale=scale, department=department,
        )
        assignments = (
            ('Águia da Paz', members[3]),
            ('Frutos do Espírito', members[4]),
        )
        for team_name, member in assignments:
            team = Team.objects.filter(
                department=department, name=team_name,
            ).first()
            if team is None:
                continue
            function = DepartmentFunction.objects.filter(
                department=department, team=team, name='Vocal',
            ).first()
            if function is None:
                function = DepartmentFunction.objects.create(
                    department=department,
                    team=team,
                    name='Vocal',
                            sort_order=1,
                )
            position, _ = ActivityPosition.objects.get_or_create(
                activity=activity,
                department=department,
                function=function,
                defaults={'team': team, 'required_count': 1},
            )
            if position.team_id != team.id:
                position.team = team
                position.save(update_fields=['team', 'updated_at'])
            collaborator, _ = Collaborator.objects.get_or_create(
                department=department,
                member=member,
                defaults={
                    'team': team,
                    'source': Collaborator.Source.MEMBER,
                },
            )
            if collaborator.team_id != team.id:
                collaborator.team = team
                collaborator.save(update_fields=['team', 'updated_at'])
            Participation.objects.get_or_create(
                scale=scale,
                collaborator=collaborator,
                defaults={
                    'scale_section': section,
                    'position': position,
                    'status': Participation.Status.CONFIRMED,
                    'source': Participation.Source.APP,
                    'confirmed_at': timezone.now(),
                },
            )

    def _seed_worship_groups(self, department, function, members):
        """Grupos fictícios de Louvor com funções iguais e pessoas no Geral."""
        aguia, _ = Team.objects.get_or_create(
            department=department, name='Águia da Paz',
            defaults={'sort_order': 1},
        )
        frutos, _ = Team.objects.get_or_create(
            department=department, name='Frutos do Espírito',
            defaults={'sort_order': 2},
        )
        siloe, _ = Team.objects.get_or_create(
            department=department, name='Siloé',
            defaults={'sort_order': 3},
        )
        # A função Vocal criada pela orquestração passa a pertencer ao
        # primeiro grupo; os demais grupos têm a própria função Vocal.
        if function.team_id != aguia.id:
            function.team = aguia
            function.save(update_fields=['team', 'updated_at'])
        vocal_aguia = function
        vocal_frutos, _ = DepartmentFunction.objects.get_or_create(
            department=department, team=frutos, name='Vocal',
            defaults={'sort_order': 1},
        )
        # Siloé fica sem funções internas: as pessoas ficam só no Geral.
        siloe_functions = DepartmentFunction.objects.filter(
            department=department, team=siloe,
        )
        CollaboratorFunction.objects.filter(
            function__in=siloe_functions,
        ).delete()
        siloe_functions.update(is_active=False)
        assignments = (
            (4, aguia, vocal_aguia, True),
            (5, frutos, vocal_frutos, False),
            (6, frutos, None, False),
            (7, siloe, None, False),
        )
        for index, team, linked_function, primary in assignments:
            member = members[(index - 1) % len(members)]
            collaborator, _ = Collaborator.objects.get_or_create(
                department=department,
                member=member,
                defaults={'source': Collaborator.Source.MEMBER},
            )
            if collaborator.team_id != team.id:
                collaborator.team = team
                collaborator.save(update_fields=['team', 'updated_at'])
            if linked_function is not None:
                CollaboratorFunction.objects.get_or_create(
                    collaborator=collaborator,
                    function=linked_function,
                    defaults={'is_primary': primary},
                )
        self._seed_worship_group_leaders(department, (
            (aguia, 'lider.aguia@exemplo.invalid',
             'Liderança Águia da Paz Fictícia'),
            (frutos, 'lider.frutos@exemplo.invalid',
             'Liderança Frutos do Espírito Fictícia'),
            (siloe, 'lider.siloe@exemplo.invalid',
             'Liderança Siloé Fictícia'),
        ))

    def _seed_worship_group_leaders(self, department, leaders):
        """Lideranças fictícias por grupo, sem papel de liderança do depto."""
        church = department.church
        for team, email, name in leaders:
            user = User.objects.filter(email=email).first()
            if user is None:
                user = User.objects.create_user(
                    email=email,
                    password='senha123',
                    name=name,
                    church=church,
                    is_active=True,
                )
            ChurchMembership.objects.get_or_create(
                user=user,
                church=church,
                defaults={'role': ChurchMembership.Role.MEMBRO},
            )
            TeamRole.objects.get_or_create(
                team=team,
                user=user,
                role=TeamRole.Role.LEADER,
                defaults={'is_active': True},
            )

    def _seed_worship_order(self, activity, church):
        """Ordem do culto do cenário principal, com grupos intercalados.

        Exemplo didático: Águia da Paz (1º), Ofertório (2º), Frutos do
        Espírito (3º) e Preletor (4º). O Dirigente fica independente da ordem.
        """
        scale = Scale.objects.filter(activity=activity).first()
        if scale is None:
            return
        department = Department.objects.filter(
            church=church, name='Louvor',
        ).order_by('id').first()
        if department is None:
            return
        aguia = Team.objects.filter(
            department=department, name='Águia da Paz',
        ).first()
        frutos = Team.objects.filter(
            department=department, name='Frutos do Espírito',
        ).first()
        ofertorio = ActivityServiceRole.objects.filter(
            activity=activity, name='Ofertório',
        ).first()
        preletor = ActivityServiceRole.objects.filter(
            activity=activity, name='Preletor',
        ).first()
        items = []
        sources = (
            ('TEAM', aguia, 'Águia da Paz'),
            ('SERVICE_ROLE', ofertorio, 'Ofertório'),
            ('TEAM', frutos, 'Frutos do Espírito'),
            ('SERVICE_ROLE', preletor, 'Preletor'),
        )
        for kind, target, label in sources:
            if target is None:
                continue
            items.append(ActivityOrderItem(
                scale=scale,
                kind=kind,
                team=target if kind == 'TEAM' else None,
                service_role=target if kind == 'SERVICE_ROLE' else None,
                label=label,
                sort_order=len(items),
            ))
        ActivityOrderItem.objects.filter(scale=scale).delete()
        ActivityOrderItem.objects.bulk_create(items)

    def _seed_scale(self, activity, department, collaborators):
        scale, _ = Scale.objects.get_or_create(activity=activity)
        if scale.status == Scale.Status.DRAFT:
            scale.status = Scale.Status.PUBLISHED
            scale.version = max(scale.version, 1)
            scale.published_at = timezone.now()
            scale.save(update_fields=[
                'status', 'version', 'published_at', 'updated_at',
            ])
        section, _ = ScaleSection.objects.get_or_create(
            scale=scale, department=department,
        )
        functions = list(getattr(self, '_primary_functions', ()))
        if len(functions) < 3:
            return
        photography, transmission, sound = functions[:3]
        planned = (
            (photography, [
                (0, Participation.Status.CONFIRMED),
                (1, Participation.Status.PENDING),
            ]),
            (transmission, [
                (2, Participation.Status.CONFIRMED),
                (3, Participation.Status.CONFIRMED),
            ]),
            (sound, [
                (4, Participation.Status.CONFIRMED),
                (5, Participation.Status.PENDING),
            ]),
        )
        for function, assignments in planned:
            position, _ = ActivityPosition.objects.get_or_create(
                activity=activity,
                department=department,
                function=function,
                defaults={'required_count': len(assignments)},
            )
            if (
                position.required_count != len(assignments)
                or position.team_id is not None
            ):
                position.required_count = len(assignments)
                position.team = None
                position.save(update_fields=[
                    'required_count', 'team', 'updated_at',
                ])
            for index, status in assignments:
                if index >= len(collaborators):
                    continue
                confirmed = status == Participation.Status.CONFIRMED
                Participation.objects.get_or_create(
                    scale=scale,
                    collaborator=collaborators[index],
                    defaults={
                        'scale_section': section,
                        'position': position,
                        'status': status,
                        'source': Participation.Source.APP,
                        'confirmed_at': timezone.now() if confirmed else None,
                    },
                )
