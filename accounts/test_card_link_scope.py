"""Matriz do escopo família e dos vínculos de responsável (US3)."""
from datetime import date, timedelta

from django.test import TestCase
from django.utils import timezone

from accounts import card_links
from accounts.factories import make_church, make_member
from accounts.models import CardAccessLink, MemberRelative


class FamilyScopeTests(TestCase):
    def setUp(self):
        self.church = make_church(
            'Igreja Escopo',
            card_valid_until=timezone.localdate() + timedelta(days=365),
        )
        self.adult = make_member(
            self.church,
            name='Maria da Silva',
            birth_date=date(1985, 4, 12),
            phone='(83) 99999-0001',
        )
        self.spouse = make_member(
            self.church,
            name='João de Souza',
            birth_date=date(1983, 7, 9),
            phone='(83) 98888-0002',
        )
        self.minor = make_member(
            self.church,
            name='Ana Beatriz da Silva',
            birth_date=date(2012, 9, 3),
            phone='(83) 97777-0003',
        )
        MemberRelative.objects.create(
            member=self.adult,
            name='João de Souza',
            kinship=MemberRelative.Kinship.CONJUGE,
            birth_date=self.spouse.birth_date,
            phone=self.spouse.phone,
        )
        MemberRelative.objects.create(
            member=self.adult,
            name='Ana Beatriz da Silva',
            kinship=MemberRelative.Kinship.FILHO,
            birth_date=self.minor.birth_date,
            phone=self.minor.phone,
        )
        MemberRelative.objects.create(
            member=self.minor,
            name='Maria da Silva',
            kinship=MemberRelative.Kinship.PAI,
            birth_date=self.adult.birth_date,
            phone=self.adult.phone,
            is_guardian=True,
        )

    def _link(self, member, link_type, guardian_relative=None, phone=None):
        return CardAccessLink.objects.create(
            church=member.church,
            anchor_member=member,
            guardian_relative=guardian_relative,
            link_type=link_type,
            recipient_phone=phone,
            token_hash=f'token-{CardAccessLink.objects.count()}',
            state=CardAccessLink.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
            max_attempts=3,
        )

    def test_adult_scope_includes_titular_spouse_and_minor(self):
        scope = card_links.adult_scope(self.adult)

        self.assertEqual(
            [(entry.member.id, entry.label) for entry in scope.entries],
            [
                (self.adult.id, 'TITULAR'),
                (self.spouse.id, 'CONJUGE'),
                (self.minor.id, 'DEPENDENTE'),
            ],
        )
        self.assertEqual(
            scope.authorized_birth_dates,
            [self.adult.birth_date, self.spouse.birth_date],
        )
        self.assertTrue(scope.includes_minor)

    def test_reverse_spouse_direction_is_found(self):
        # Remove a direção do titular e deixa apenas o cônjuge listando-o.
        MemberRelative.objects.filter(
            member=self.adult,
            kinship=MemberRelative.Kinship.CONJUGE,
        ).delete()
        MemberRelative.objects.create(
            member=self.spouse,
            name=self.adult.name,
            kinship=MemberRelative.Kinship.CONJUGE,
            birth_date=self.adult.birth_date,
            phone=self.adult.phone,
        )

        scope = card_links.adult_scope(self.adult)

        self.assertIn(self.spouse.id, {entry.member.id for entry in scope.entries})

    def test_minor_direct_scope_is_only_the_minor(self):
        link = self._link(
            self.minor,
            CardAccessLink.LinkType.MINOR_DIRECT,
            phone='5583977770003',
        )

        scope = card_links.scope_for_link(link)

        self.assertEqual(
            [(entry.member.id, entry.label) for entry in scope.entries],
            [(self.minor.id, 'TITULAR')],
        )
        self.assertEqual(scope.authorized_birth_dates, [self.minor.birth_date])

    def test_guardian_shared_phone_accepts_all_group_guardians(self):
        second = MemberRelative.objects.create(
            member=self.minor,
            name='Joana Souza',
            kinship=MemberRelative.Kinship.MAE,
            birth_date=date(1980, 2, 2),
            phone=self.adult.phone,
            is_guardian=True,
        )
        first = MemberRelative.objects.get(
            member=self.minor,
            name=self.adult.name,
        )
        link = self._link(
            self.minor,
            CardAccessLink.LinkType.GUARDIAN,
            guardian_relative=first,
            phone='5583999990001',
        )

        scope = card_links.scope_for_link(link)

        self.assertEqual(scope.authorized_birth_dates, [self.minor.birth_date])
        self.assertNotIn(self.adult.birth_date, scope.authorized_birth_dates)
        self.assertNotIn(second.birth_date, scope.authorized_birth_dates)
        self.assertEqual(
            [(entry.member.id, entry.label) for entry in scope.entries],
            [(self.minor.id, 'TITULAR')],
        )

    def test_guardian_groups_are_by_normalized_phone(self):
        MemberRelative.objects.create(
            member=self.minor,
            name='Joana Souza',
            kinship=MemberRelative.Kinship.MAE,
            birth_date=date(1980, 2, 2),
            phone='(83) 99999-0001',
            is_guardian=True,
        )

        groups = card_links.guardian_groups(self.minor)

        self.assertEqual(list(groups), ['5583999990001'])
        self.assertEqual(len(groups['5583999990001']), 2)

    def test_inactive_and_unrelated_members_do_not_enter_scope(self):
        inactive = make_member(
            self.church,
            name='Parente Inativo',
            birth_date=date(2010, 1, 1),
            phone='(83) 96666-0004',
            status='INACTIVE',
        )
        MemberRelative.objects.create(
            member=self.adult,
            name=inactive.name,
            kinship=MemberRelative.Kinship.FILHO,
            birth_date=inactive.birth_date,
            phone=inactive.phone,
        )
        unrelated = make_member(
            self.church,
            name='Pessoa Sem Vínculo',
            birth_date=date(1990, 1, 1),
            phone='(83) 95555-0005',
        )

        ids = {entry.member.id for entry in card_links.adult_scope(self.adult).entries}

        self.assertNotIn(inactive.id, ids)
        self.assertNotIn(unrelated.id, ids)

    def test_dedupe_when_both_directions_point_to_same_child(self):
        MemberRelative.objects.create(
            member=self.minor,
            name=self.adult.name,
            kinship=MemberRelative.Kinship.MAE,
            birth_date=self.adult.birth_date,
            phone=self.adult.phone,
            is_guardian=True,
        )

        scope = card_links.adult_scope(self.adult)
        ids = [entry.member.id for entry in scope.entries]

        self.assertEqual(ids.count(self.minor.id), 1)

    def test_accents_and_particles_match_names(self):
        self.adult.name = 'Máría da Silva'
        self.adult.save(update_fields=['name'])
        # O relativo guarda a forma sem acento; o casamento normaliza.
        self.assertIn(
            self.spouse.id,
            {entry.member.id for entry in card_links.adult_scope(self.adult).entries},
        )

    def test_spouse_relative_without_member_is_not_in_scope(self):
        MemberRelative.objects.create(
            member=self.adult,
            name='Cônjuge Sem Cadastro',
            kinship=MemberRelative.Kinship.CONJUGE,
            birth_date=date(1984, 5, 5),
            phone='(83) 94444-0006',
        )

        names = {entry.member.name for entry in card_links.adult_scope(self.adult).entries}

        self.assertNotIn('Cônjuge Sem Cadastro', names)

    def test_scope_for_link_recomputes_and_revokes_when_anchor_inactive(self):
        link = self._link(self.adult, CardAccessLink.LinkType.ADULT, phone='5583999990001')
        self.adult.status = 'INACTIVE'
        self.adult.save(update_fields=['status'])

        scope = card_links.scope_for_link(link)

        self.assertEqual(scope.entries, [])

    def test_legacy_minor_scope_uses_only_the_minor_dob(self):
        guardian = MemberRelative.objects.get(
            member=self.minor,
            name=self.adult.name,
        )
        link = self._link(self.minor, CardAccessLink.LinkType.LEGACY)

        scope = card_links.scope_for_link(link)

        self.assertEqual(
            [(entry.member.id, entry.label) for entry in scope.entries],
            [(self.minor.id, 'TITULAR')],
        )
        self.assertEqual(scope.authorized_birth_dates, [self.minor.birth_date])
        self.assertNotIn(guardian.birth_date, scope.authorized_birth_dates)

    def test_multiple_guardians_with_different_phones_do_not_revoke_each_other(self):
        second = MemberRelative.objects.create(
            member=self.minor,
            name='Joana Souza',
            kinship=MemberRelative.Kinship.MAE,
            birth_date=date(1980, 2, 2),
            phone='(83) 93333-0007',
            is_guardian=True,
        )
        first = MemberRelative.objects.get(
            member=self.minor,
            name=self.adult.name,
        )
        first_link, _ = card_links.create_access_link(
            anchor_member=self.minor,
            link_type=CardAccessLink.LinkType.GUARDIAN,
            recipient_phone=first.phone,
            guardian_relative=first,
            max_attempts=3,
        )
        second_link, _ = card_links.create_access_link(
            anchor_member=self.minor,
            link_type=CardAccessLink.LinkType.GUARDIAN,
            recipient_phone=second.phone,
            guardian_relative=second,
            max_attempts=3,
        )

        first_link.refresh_from_db()
        second_link.refresh_from_db()
        self.assertEqual(first_link.state, CardAccessLink.State.ACTIVE)
        self.assertEqual(second_link.state, CardAccessLink.State.ACTIVE)
