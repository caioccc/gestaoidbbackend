"""Contratos da API staff de links de carteirinha (US1)."""
import hashlib
from datetime import date, timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import card_links
from accounts.factories import make_church, make_member, make_user_with_membership
from accounts.models import (
    AuditEvent,
    CardAccessLink,
    CardViewSession,
    ChurchMembership,
    MemberRelative,
)

STAFF_EMAIL = 'secretaria@exemplo.invalid'


def _first_name(name):
    return (name or '').strip().split(' ', 1)[0]


class CardLinkStaffTests(TestCase):
    def setUp(self):
        self.church = make_church(
            'Igreja Carteirinha',
            card_valid_until=timezone.localdate() + timedelta(days=365),
        )
        self.other_church = make_church('Outra Igreja')
        self.staff = make_user_with_membership(
            STAFF_EMAIL,
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.treasurer = make_user_with_membership(
            'tesoureiro@exemplo.invalid',
            self.church,
            ChurchMembership.Role.TESOUREIRO,
        )
        self.other_staff = make_user_with_membership(
            'outra@exemplo.invalid',
            self.other_church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.adult = make_member(
            self.church,
            name='Maria Clara de Souza',
            birth_date=date(1985, 4, 12),
            phone='(83) 99999-0001',
            cpf='11122233344',
        )
        self.spouse = make_member(
            self.church,
            name='João da Silva',
            birth_date=date(1983, 7, 9),
            phone='(83) 98888-0002',
        )
        self.minor = make_member(
            self.church,
            name='Ana Beatriz de Souza',
            birth_date=date(2012, 9, 3),
            phone='(83) 97777-0003',
        )
        MemberRelative.objects.create(
            member=self.adult,
            name=self.spouse.name,
            kinship=MemberRelative.Kinship.CONJUGE,
            birth_date=self.spouse.birth_date,
            phone=self.spouse.phone,
        )
        MemberRelative.objects.create(
            member=self.adult,
            name=self.minor.name,
            kinship=MemberRelative.Kinship.FILHO,
            birth_date=self.minor.birth_date,
            phone=self.minor.phone,
        )
        self.guardian_relative = MemberRelative.objects.create(
            member=self.minor,
            name=self.adult.name,
            kinship=MemberRelative.Kinship.PAI,
            birth_date=self.adult.birth_date,
            phone=self.adult.phone,
            is_guardian=True,
        )

    def _client(self, user=None):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user=user)
        return client

    def _options(self, member=None):
        return self._client(self.staff).get(
            reverse('member-card-link-options', args=[(member or self.adult).id]),
        )

    def _create(self, payload, member=None):
        return self._client(self.staff).post(
            reverse('member-card-link-create', args=[(member or self.adult).id]),
            payload,
            format='json',
        )

    def test_options_requires_card_link_role(self):
        no_auth = self._client().get(
            reverse('member-card-link-options', args=[self.adult.id]),
        )
        self.assertIn(no_auth.status_code, (401, 403))

        forbidden = self._client(self.treasurer).get(
            reverse('member-card-link-options', args=[self.adult.id]),
        )
        self.assertEqual(forbidden.status_code, 403)

    def test_options_scope_adult_defaults_to_single_and_offers_family(self):
        response = self._options()

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['member']['id'], self.adult.id)
        self.assertFalse(data['member']['is_minor'])
        self.assertTrue(data['adult_options']['available'])
        self.assertIsNone(data['minor_options'])
        single = data['adult_options']['scope_preview']
        self.assertEqual(
            [(item['member_id'], item['label']) for item in single],
            [(self.adult.id, 'TITULAR')],
        )
        family = {
            item['member_id']: item
            for item in data['adult_options']['family_scope_preview']
        }
        self.assertEqual(family[self.adult.id]['label'], 'TITULAR')
        self.assertEqual(family[self.spouse.id]['label'], 'CONJUGE')
        self.assertEqual(family[self.minor.id]['label'], 'DEPENDENTE')
        self.assertFalse(family[self.adult.id]['is_minor'])
        self.assertFalse(family[self.spouse.id]['is_minor'])
        self.assertTrue(family[self.minor.id]['is_minor'])
        self.assertTrue(data['adult_options']['family_available'])
        self.assertTrue(data['adult_options']['family_shared_dob'])
        self.assertEqual(data['adult_options']['max_attempts'], 5)
        self.assertEqual(data['adult_options']['family_max_attempts'], 3)
        phones = {p['label'] for p in data['adult_options']['phones']}
        self.assertEqual(phones, {'Titular', 'Cônjuge'})
        self.assertEqual(data['active_links'], [])
        self.assertEqual(data['pendencies'], [])

    def test_options_marks_missing_dob_and_blocks_generation(self):
        self.adult.birth_date = None
        self.adult.save(update_fields=['birth_date'])

        response = self._options()

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data['adult_options']['available'])
        self.assertIn('MISSING_DOB', {p['code'] for p in data['pendencies']})
        create = self._create({
            'link_type': 'ADULT',
            'recipient_phone': self.adult.phone,
        })
        self.assertEqual(create.status_code, 400)
        self.assertEqual(CardAccessLink.objects.count(), 0)

    def test_options_marks_expired_card_and_blocks_generation(self):
        self.church.card_valid_until = timezone.localdate() - timedelta(days=1)
        self.church.save(update_fields=['card_valid_until'])

        response = self._options()

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data['adult_options']['available'])
        self.assertIn('CARD_EXPIRED', {p['code'] for p in data['pendencies']})
        create = self._create({
            'link_type': 'ADULT',
            'recipient_phone': self.adult.phone,
        })
        self.assertEqual(create.status_code, 400)
        self.assertIn('CARD_EXPIRED', {p['code'] for p in create.json()['pendencies']})

    def test_options_marks_inactive_member(self):
        self.adult.status = 'INACTIVE'
        self.adult.save(update_fields=['status'])

        response = self._options()

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data['adult_options']['available'])
        self.assertIn('MEMBER_INACTIVE', {p['code'] for p in data['pendencies']})

    @override_settings(FRONTEND_URL='https://app.exemplo')
    def test_create_adult_link_returns_token_once_and_audits_without_token(self):
        response = self._create({
            'link_type': 'ADULT',
            'recipient_phone': self.spouse.phone,
        })

        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertTrue(data['url'].startswith('https://app.exemplo/cartao/'))
        token = data['url'].rsplit('/', 1)[-1]
        self.assertEqual(len(token), 43)
        link = CardAccessLink.objects.get(pk=data['id'])
        self.assertEqual(link.token_hash, hashlib.sha256(token.encode()).hexdigest())
        self.assertEqual(link.recipient_phone, '5583988880002')
        self.assertEqual(data['recipient_label'], 'João')
        self.assertIn('Olá, João!', data['message_text'])
        self.assertIn('Carteirinha de Maria na Igreja Carteirinha:', data['message_text'])
        self.assertIn('data de nascimento de Maria', data['message_text'])
        self.assertLessEqual(len(data['message_text'].splitlines()), 4)
        self.assertIn(data['url'], data['message_text'])
        self.assertIn('7 dias', data['message_text'])
        self.assertIn('Não compartilhe.', data['message_text'])
        self.assertNotIn('Ana', data['message_text'])
        self.assertNotIn('11122233344', data['message_text'])
        self.assertIn('wa.me/5583988880002', data['whatsapp_url'])
        self.assertEqual(data['max_attempts'], 5)
        self.assertEqual(len(data['scope_preview']), 1)
        self.assertFalse(link.include_family)

        event = AuditEvent.objects.get(action=AuditEvent.Action.CARD_LINK_CREATED)
        self.assertEqual(event.entity_id, link.id)
        self.assertNotIn(token, str(event.metadata))
        self.assertEqual(
            event.metadata.get('recipient_phone_masked'),
            '***0002',
        )

    @override_settings(FRONTEND_URL='https://app.exemplo')
    def test_create_adult_link_can_include_the_family(self):
        response = self._create({
            'link_type': 'ADULT',
            'recipient_phone': self.adult.phone,
            'include_family': True,
        })

        self.assertEqual(response.status_code, 201)
        data = response.json()
        link = CardAccessLink.objects.get(pk=data['id'])
        self.assertTrue(link.include_family)
        self.assertEqual(data['max_attempts'], 3)
        self.assertEqual(
            [(item['member_id'], item['label']) for item in data['scope_preview']],
            [
                (self.adult.id, 'TITULAR'),
                (self.spouse.id, 'CONJUGE'),
                (self.minor.id, 'DEPENDENTE'),
            ],
        )
        self.assertIn('Carteirinhas da família na Igreja Carteirinha:', data['message_text'])
        self.assertIn('data de nascimento de Maria ou João', data['message_text'])

    def test_options_hide_family_when_adult_has_no_family(self):
        lonely = make_member(
            self.church,
            name='Adulto Sem Família',
            birth_date=date(1990, 1, 1),
            phone='(83) 95555-0009',
        )

        response = self._options(lonely)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data['adult_options']['family_available'])
        self.assertFalse(data['adult_options']['family_shared_dob'])
        self.assertEqual(
            [(item['member_id'], item['label']) for item in data['adult_options']['scope_preview']],
            [(lonely.id, 'TITULAR')],
        )
        self.assertEqual(data['adult_options']['max_attempts'], 5)

        created = self._create(
            {
                'link_type': 'ADULT',
                'recipient_phone': lonely.phone,
                'include_family': True,
            },
            member=lonely,
        )
        self.assertEqual(created.status_code, 201)
        link = CardAccessLink.objects.get(pk=created.json()['id'])
        self.assertFalse(link.include_family)
        self.assertEqual(created.json()['max_attempts'], 5)

    def test_create_adult_link_with_ineligible_phone_is_rejected(self):
        response = self._create({
            'link_type': 'ADULT',
            'recipient_phone': '(83) 90000-0000',
        })

        self.assertEqual(response.status_code, 400)
        self.assertIn('INVALID_PHONE', {p['code'] for p in response.json()['pendencies']})
        self.assertEqual(CardAccessLink.objects.count(), 0)

    def test_new_link_revokes_previous_link_for_same_phone(self):
        first = self._create({
            'link_type': 'ADULT',
            'recipient_phone': self.adult.phone,
        })
        second = self._create({
            'link_type': 'ADULT',
            'recipient_phone': self.adult.phone,
        })

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        old = CardAccessLink.objects.get(pk=first.json()['id'])
        new = CardAccessLink.objects.get(pk=second.json()['id'])
        self.assertEqual(old.state, CardAccessLink.State.REVOKED)
        self.assertEqual(old.revoke_reason, 'NEW_LINK')
        self.assertEqual(new.state, CardAccessLink.State.ACTIVE)

    def test_minor_direct_shows_only_the_minor_and_generic_message(self):
        response = self._create(
            {'link_type': 'MINOR_DIRECT'},
            member=self.minor,
        )

        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(data['max_attempts'], 3)
        self.assertEqual(
            [(item['member_id'], item['label']) for item in data['scope_preview']],
            [(self.minor.id, 'TITULAR')],
        )
        self.assertNotIn('Ana', data['message_text'])
        self.assertIn('Sua carteirinha na Igreja Carteirinha:', data['message_text'])
        self.assertIn('sua data de nascimento', data['message_text'])

    def test_minor_without_guardian_requires_explicit_ack(self):
        isolated = make_member(
            self.church,
            name='Menor Sem Responsável',
            birth_date=date(2014, 5, 18),
            phone='(83) 95555-0010',
        )

        blocked = self._create(
            {'link_type': 'MINOR_DIRECT'},
            member=isolated,
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertIn(
            'GUARDIAN_ACK_REQUIRED',
            {p['code'] for p in blocked.json()['pendencies']},
        )
        self.assertFalse(
            CardAccessLink.objects.filter(anchor_member=isolated).exists()
        )

        created = self._create(
            {
                'link_type': 'MINOR_DIRECT',
                'acknowledge_missing_guardian': True,
            },
            member=isolated,
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()['max_attempts'], 3)

    def test_minor_direct_requires_own_phone(self):
        self.minor.phone = ''
        self.minor.save(update_fields=['phone'])

        response = self._create(
            {'link_type': 'MINOR_DIRECT'},
            member=self.minor,
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('MISSING_PHONE', {p['code'] for p in response.json()['pendencies']})

    def test_guardian_flow_shows_only_the_minor(self):
        response = self._create(
            {
                'link_type': 'GUARDIAN',
                'guardian_relative_id': self.guardian_relative.id,
                'include_family': True,
            },
            member=self.minor,
        )

        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(
            [(item['member_id'], item['label']) for item in data['scope_preview']],
            [(self.minor.id, 'TITULAR')],
        )
        self.assertEqual(data['max_attempts'], 3)
        link = CardAccessLink.objects.get(pk=data['id'])
        self.assertFalse(link.include_family)
        self.assertIn('Olá, Maria!', data['message_text'])
        self.assertIn('Carteirinha de Ana na Igreja Carteirinha:', data['message_text'])
        self.assertIn('a data de nascimento de Ana', data['message_text'])
        self.assertIn('Link válido por 7 dias.', data['message_text'])
        self.assertIn('Não compartilhe.', data['message_text'])
        self.assertNotIn('família', data['message_text'])

    def test_minor_options_and_active_link_show_guardian_kinship(self):
        response = self._options(self.minor)

        self.assertEqual(response.status_code, 200)
        guardians = response.json()['minor_options']['guardians']
        self.assertEqual(guardians[0]['names'], [self.adult.name])
        self.assertEqual(guardians[0]['kinships'], ['PAI'])

        created = self._create(
            {
                'link_type': 'GUARDIAN',
                'guardian_relative_id': self.guardian_relative.id,
            },
            member=self.minor,
        )
        self.assertEqual(created.status_code, 201)

        options = self._options(self.minor).json()
        active = options['active_links'][0]
        self.assertEqual(active['card_owner_name'], self.minor.name)
        self.assertEqual(active['recipient_name'], self.adult.name)
        self.assertEqual(active['recipient_kinship'], 'PAI')

    def test_guardian_link_does_not_require_guardian_dob(self):
        self.guardian_relative.birth_date = None
        self.guardian_relative.save(update_fields=['birth_date'])

        response = self._create(
            {
                'link_type': 'GUARDIAN',
                'guardian_relative_id': self.guardian_relative.id,
            },
            member=self.minor,
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            [(item['member_id'], item['label']) for item in response.json()['scope_preview']],
            [(self.minor.id, 'TITULAR')],
        )

    def test_guardian_flow_requires_authorized_guardian(self):
        response = self._create(
            {'link_type': 'GUARDIAN', 'guardian_relative_id': 999999},
            member=self.minor,
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('INVALID_GUARDIAN', {p['code'] for p in response.json()['pendencies']})

    def test_mark_sent_is_idempotent_and_audited(self):
        created = self._create({
            'link_type': 'ADULT',
            'recipient_phone': self.adult.phone,
        }).json()

        first = self._client(self.staff).post(
            reverse('member-card-link-send', args=[created['id']]),
        )
        second = self._client(self.staff).post(
            reverse('member-card-link-send', args=[created['id']]),
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        first_sent = first.json()['sent_at']
        self.assertEqual(second.json()['sent_at'], first_sent)
        link = CardAccessLink.objects.get(pk=created['id'])
        self.assertIsNotNone(link.sent_at)
        self.adult.refresh_from_db()
        self.assertTrue(self.adult.card_digital_sent)
        self.assertFalse(self.adult.card_digital_received)
        self.assertEqual(
            AuditEvent.objects.filter(action=AuditEvent.Action.CARD_LINK_SENT).count(),
            1,
        )

    def test_revoke_link_and_session_audited(self):
        created = self._create({
            'link_type': 'ADULT',
            'recipient_phone': self.adult.phone,
        }).json()
        link = CardAccessLink.objects.get(pk=created['id'])
        session_token = 'session-token-for-test'
        CardViewSession.objects.create(
            link=link,
            token_hash=hashlib.sha256(session_token.encode()).hexdigest(),
            state='ACTIVE',
            expires_at=timezone.now() + timedelta(hours=24),
        )

        response = self._client(self.staff).post(
            reverse('member-card-link-revoke', args=[link.id]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['state'], 'REVOKED')
        link.refresh_from_db()
        link.session.refresh_from_db()
        self.assertEqual(link.state, CardAccessLink.State.REVOKED)
        self.assertEqual(link.session.state, 'REVOKED')
        self.assertEqual(
            AuditEvent.objects.filter(action=AuditEvent.Action.CARD_LINK_REVOKED).count(),
            1,
        )

    def test_staff_from_another_church_gets_404(self):
        response = self._client(self.other_staff).get(
            reverse('member-card-link-options', args=[self.adult.id]),
        )

        self.assertEqual(response.status_code, 404)


class CardLinkAvatarTests(TestCase):
    """Foto correta por pessoa no modal de compartilhamento (US2)."""

    def setUp(self):
        self.church = make_church(
            'Igreja Avatar',
            card_valid_until=timezone.localdate() + timedelta(days=365),
        )
        self.staff = make_user_with_membership(
            STAFF_EMAIL,
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.staff)
        self.photo_member = make_member(
            self.church,
            name='Responsável Com Foto',
            birth_date=date(1985, 1, 1),
            phone='(83) 91111-0001',
            photo='members/parent.png',
        )

    def test_guardian_group_uses_first_available_linked_photo(self):
        minor = make_member(
            self.church,
            name='Menor Fictício',
            birth_date=date(2015, 1, 1),
            phone='',
        )
        MemberRelative.objects.create(
            member=minor,
            name='A Sem Vínculo',
            kinship=MemberRelative.Kinship.PAI,
            phone='(83) 92222-0002',
            is_guardian=True,
        )
        MemberRelative.objects.create(
            member=minor,
            name='Z Com Vínculo',
            kinship=MemberRelative.Kinship.MAE,
            phone='(83) 92222-0002',
            is_guardian=True,
            linked_member=self.photo_member,
        )

        response = self.client.get(
            reverse('member-card-link-options', args=[minor.id]),
        )

        self.assertEqual(response.status_code, 200)
        guardians = response.json()['minor_options']['guardians']
        group = next(
            item for item in guardians
            if item['phone'] == '(83) 92222-0002'
        )
        self.assertEqual(group['photo'], '/media/members/parent.png')

    def test_relative_option_uses_only_the_linked_member_photo(self):
        adult = make_member(
            self.church,
            name='Adulto Fictício',
            birth_date=date(1980, 3, 3),
            phone='(83) 93333-0003',
        )
        MemberRelative.objects.create(
            member=adult,
            name=self.photo_member.name,
            kinship=MemberRelative.Kinship.IRMAO,
            birth_date=self.photo_member.birth_date,
            phone='(83) 94444-0004',
            linked_member=self.photo_member,
        )

        response = self.client.get(
            reverse('member-card-link-options', args=[adult.id]),
        )

        self.assertEqual(response.status_code, 200)
        options = response.json()['adult_options']['relative_options']
        option = next(
            item for item in options
            if item['linked_member_id'] == self.photo_member.id
        )
        self.assertEqual(option['photo'], '/media/members/parent.png')
