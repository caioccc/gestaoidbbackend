from django.core.management.base import BaseCommand

from cfo.models import CFOMembership


STAFF_ROLES = {
    CFOMembership.Role.DIRETOR_CFO,
    CFOMembership.Role.LIDER_CFO,
    CFOMembership.Role.PROFESSOR_CFO,
}


class Command(BaseCommand):
    help = (
        'Preenche CFOMembership.user a partir de member.user quando ausente. '
        'Use --dry-run para apenas listar o que seria corrigido.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Não salva alterações; apenas mostra o que seria feito.',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        qs = (
            CFOMembership.objects.filter(user__isnull=True, member__user__isnull=False)
            .select_related('member', 'member__user', 'church')
            .order_by('id')
        )
        fixed = 0
        for membership in qs:
            fixed += 1
            user = membership.member.user
            label = (
                f'#{membership.id} church={membership.church_id} '
                f'role={membership.role} member={membership.member_id} -> user={user.id}'
            )
            if dry_run:
                self.stdout.write(f'[dry-run] {label}')
                continue
            membership.user = user
            membership.save(update_fields=['user', 'updated_at'])
            self.stdout.write(self.style.SUCCESS(label))

        missing = (
            CFOMembership.objects.filter(
                user__isnull=True,
                member__user__isnull=True,
                role__in=STAFF_ROLES,
            )
            .select_related('member', 'church')
            .order_by('id')
        )
        missing_count = 0
        for membership in missing:
            missing_count += 1
            member_name = membership.member.name if membership.member_id else '-'
            self.stdout.write(
                self.style.WARNING(
                    f'PENDENTE #{membership.id} church={membership.church_id} '
                    f'role={membership.role} member={membership.member_id} '
                    f'({member_name}): sem conta de acesso vinculada.'
                )
            )

        action = 'Seriam corrigidos' if dry_run else 'Corrigidos'
        self.stdout.write(
            self.style.SUCCESS(
                f'{action}: {fixed}. Pendentes sem usuário (equipe): {missing_count}.'
            )
        )
