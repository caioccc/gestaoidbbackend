"""Ciclo de entrega, snapshot e reenvio da carteirinha digital."""
from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import card_delivery, card_links, services
from accounts.card_fields import (
    CARD_CHURCH_KEYS,
    CARD_FIELD_MAP,
    CARD_KEYS,
    CARD_SCHEMA_VERSION,
    build_card_snapshot,
    diff_card_snapshot,
)
from accounts.card_links import _card_member_payload
from accounts.factories import make_church, make_member, make_user_with_membership
from accounts.models import (
    CardAccessLink,
    ChurchMembership,
    Member,
    MemberRelative,
)
from accounts.serializers import MemberRelativeSerializer, MemberSerializer


class CardDeliveryReissueTests(TestCase):
    def setUp(self):
        self.church = make_church(
            'Igreja Reenvio',
            card_valid_until=date(2027, 12, 31),
        )
        self.staff = make_user_with_membership(
            'secretaria.reenvio@exemplo.invalid',
            self.church,
            ChurchMembership.Role.SECRETARIA,
        )
        self.member = make_member(
            self.church,
            name='Maria Reenvio',
            birth_date=date(1985, 4, 12),
            phone='(83) 99999-0001',
        )

    def _deliver(self, member=None, received=True):
        member = member or self.member
        card_delivery.mark_delivery(member, received=received)
        member.refresh_from_db()
        return member

    def test_snapshot_contract_covers_member_payload_and_schema_version(self):
        payload_keys = set(_card_member_payload(self.member))
        self.assertTrue(payload_keys)
        for key in payload_keys:
            self.assertIn(f'member.{key}', CARD_FIELD_MAP)
        self.assertEqual(build_card_snapshot(self.member)['schema_version'], CARD_SCHEMA_VERSION)
        self.assertIn('church.card_valid_until', CARD_KEYS)
        self.assertIn('church.cnpj', CARD_KEYS)
        self.assertTrue(CARD_CHURCH_KEYS)

    def test_legacy_snapshot_without_cnpj_matches_empty_profile(self):
        snapshot = build_card_snapshot(self.member)
        snapshot['schema_version'] = 2
        snapshot['values'].pop('church.cnpj')
        snapshot['policies'].pop('church.cnpj')

        self.assertEqual(
            diff_card_snapshot(snapshot, build_card_snapshot(self.member)),
            [],
        )

    def test_church_cnpj_change_requires_card_resend(self):
        self._deliver()
        self.church.cnpj = '26.179.257/0001-46'
        self.church.save(update_fields=['cnpj'])
        self.member.refresh_from_db()

        self.assertTrue(self.member.card_digital_needs_resend)
        self.assertIn('church.cnpj', self.member.card_digital_changed_fields)

    def test_legacy_snapshot_defaults_photo_position_to_center(self):
        snapshot = build_card_snapshot(self.member)
        snapshot['schema_version'] = 1
        snapshot['values'].pop('member.photo_position_x')
        snapshot['values'].pop('member.photo_position_y')
        snapshot['policies'].pop('member.photo_position_x')
        snapshot['policies'].pop('member.photo_position_y')

        self.assertEqual(
            diff_card_snapshot(snapshot, build_card_snapshot(self.member)),
            [],
        )

    def test_photo_position_change_requires_card_resend(self):
        self._deliver()
        self.member.photo_position_x = 25
        self.member.save(update_fields=['photo_position_x'])
        self.member.refresh_from_db()

        self.assertTrue(self.member.card_digital_needs_resend)
        self.assertIn(
            'member.photo_position_x',
            self.member.card_digital_changed_fields,
        )

    def test_member_change_after_delivery_marks_needs_resend(self):
        self._deliver()
        self.member.name = 'Maria Reenvio Alterada'
        self.member.save(update_fields=['name'])
        self.member.refresh_from_db()

        self.assertTrue(self.member.card_digital_needs_resend)
        self.assertIn('member.name', self.member.card_digital_changed_fields)
        self.assertEqual(
            card_delivery.card_state(self.member),
            card_delivery.STATE_NEEDS_RESEND,
        )
        self.assertEqual(
            MemberSerializer(self.member).data['card_digital_state'],
            card_delivery.STATE_NEEDS_RESEND,
        )

    def test_church_validity_change_creates_one_aggregate_alert(self):
        self._deliver()
        self.church.card_valid_until = date(2028, 12, 31)
        self.church.save(update_fields=['card_valid_until'])
        self.member.refresh_from_db()

        self.assertTrue(self.member.card_digital_needs_resend)
        self.assertIn(
            'church.card_valid_until',
            self.member.card_digital_changed_fields,
        )
        alerts = services.compute_church_alerts(self.church)
        config_alerts = [
            alert for alert in alerts if alert['type'] == 'card_config_changed'
        ]
        self.assertEqual(len(config_alerts), 1)
        self.assertEqual(config_alerts[0]['count'], 1)
        self.assertIn(
            'church.card_valid_until',
            config_alerts[0]['changed_fields'],
        )
        self.assertFalse(
            any(alert['type'] == 'card_member_changed' for alert in alerts)
        )

    def test_cosmetic_church_change_is_informational_without_reenvio(self):
        self._deliver()
        self.church.card_primary_color = '#123456'
        self.church.save(update_fields=['card_primary_color'])
        self.member.refresh_from_db()

        self.assertFalse(self.member.card_digital_needs_resend)
        self.assertIn('church.card_primary_color', self.member.card_digital_info_fields)
        self.assertEqual(
            card_delivery.card_state(self.member),
            card_delivery.STATE_RECEIVED,
        )
        alerts = services.compute_church_alerts(self.church)
        self.assertTrue(
            any(alert['type'] == 'card_config_info_changed' for alert in alerts)
        )
        self.assertFalse(
            any(alert['type'] == 'card_config_changed' for alert in alerts)
        )

    def test_new_link_keeps_history_but_starts_awaiting_send(self):
        self._deliver()
        card_links.create_staff_link(
            member=self.member,
            link_type=CardAccessLink.LinkType.ADULT,
            recipient_phone=self.member.phone,
            created_by=self.staff,
        )
        self.member.refresh_from_db()

        self.assertFalse(self.member.card_digital_sent)
        self.assertFalse(self.member.card_digital_received)
        self.assertTrue(self.member.card_digital_ever_sent)
        self.assertEqual(
            card_delivery.card_state(self.member),
            card_delivery.STATE_AWAITING_SEND,
        )

    def test_member_without_any_previous_delivery_stays_never_sent(self):
        self.assertEqual(
            card_delivery.card_state(self.member),
            card_delivery.STATE_NEVER_SENT,
        )

    def test_list_filters_by_digital_state(self):
        self._deliver()
        other = make_member(
            self.church,
            name='João Nunca',
            birth_date=date(1980, 1, 1),
            phone='(83) 98888-0002',
        )
        self.member.name = 'Maria Reenvio Alterada'
        self.member.save(update_fields=['name'])
        client = APIClient()
        client.force_authenticate(user=self.staff)

        resend = client.get(
            '/api/accounts/members/', {'card_status': 'needs_resend'}
        ).json()
        never = client.get(
            '/api/accounts/members/', {'card_status': 'never_sent'}
        ).json()

        self.assertEqual([row['id'] for row in resend], [self.member.id])
        self.assertEqual([row['id'] for row in never], [other.id])

    def test_relative_recipient_uses_member_card_and_member_dob(self):
        linked = make_member(
            self.church,
            name='João Vinculado',
            birth_date=date(1970, 1, 1),
            phone='(83) 97777-0009',
        )
        relative = MemberRelative.objects.create(
            member=self.member,
            name='João Vinculado',
            kinship=MemberRelative.Kinship.IRMAO,
            birth_date=date(1970, 1, 1),
            phone='(83) 97777-0009',
            linked_member=linked,
        )
        options = card_links.build_staff_options(self.member)
        option = next(
            item for item in options['adult_options']['relative_options']
            if item['relative_id'] == relative.id
        )
        self.assertEqual(option['kinship'], MemberRelative.Kinship.IRMAO)
        self.assertTrue(option['available'])
        self.assertTrue(option['photo'] is None or isinstance(option['photo'], str))

        created = card_links.create_staff_link(
            member=self.member,
            link_type=CardAccessLink.LinkType.RELATIVE,
            relative=relative,
            created_by=self.staff,
        )
        link = CardAccessLink.objects.get(pk=created['id'])
        self.assertEqual(link.link_type, CardAccessLink.LinkType.RELATIVE)
        self.assertEqual(link.recipient_phone, '5583977770009')
        scope = card_links.scope_for_link(link)
        self.assertEqual([entry.member.id for entry in scope.entries], [self.member.id])

        client = APIClient()
        client.post(
            '/api/accounts/public/card-links/exchange/',
            {'token': created['url'].rsplit('/', 1)[-1]},
            format='json',
        )
        response = client.post(
            '/api/accounts/public/card-links/confirm/',
            {'birth_date': self.member.birth_date.isoformat()},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['cards']), 1)

    def test_minor_without_phone_or_guardian_has_no_recipient(self):
        minor = make_member(
            self.church,
            name='Ana Sem Contato',
            birth_date=timezone.localdate() - timedelta(days=365 * 10),
            phone='',
        )
        options = card_links.build_staff_options(minor)
        self.assertFalse(options['minor_options']['has_recipient'])
        self.assertFalse(options['minor_options']['minor_direct']['available'])
        self.assertEqual(options['minor_options']['guardians'], [])
        with self.assertRaises(card_links.CardLinkError) as ctx:
            card_links.create_staff_link(
                member=minor,
                link_type=CardAccessLink.LinkType.MINOR_DIRECT,
                created_by=self.staff,
                acknowledge_missing_guardian=True,
            )
        self.assertIn('MISSING_PHONE', ctx.exception.codes)

    def test_card_change_alerts_respect_authorized_roles(self):
        self._deliver()
        self.member.name = 'Maria Alterada'
        self.member.save(update_fields=['name'])
        treasurer = make_user_with_membership(
            'tesoureiro.reenvio@exemplo.invalid',
            self.church,
            ChurchMembership.Role.TESOUREIRO,
        )
        staff_client = APIClient()
        staff_client.force_authenticate(user=self.staff)
        treasurer_client = APIClient()
        treasurer_client.force_authenticate(user=treasurer)

        staff_alerts = staff_client.get(reverse('alerts')).json()['alerts']
        treasurer_alerts = treasurer_client.get(reverse('alerts')).json()['alerts']

        self.assertTrue(
            any(alert['type'] == 'card_member_changed' for alert in staff_alerts)
        )
        self.assertFalse(
            any(
                alert['type'] in {
                    'card_member_changed',
                    'card_config_changed',
                    'card_config_info_changed',
                }
                for alert in treasurer_alerts
            )
        )

    def test_received_filter_excludes_outdated_cards(self):
        self._deliver()
        client = APIClient()
        client.force_authenticate(user=self.staff)

        received = client.get(
            '/api/accounts/members/', {'card_status': 'received'}
        ).json()
        self.assertEqual([row['id'] for row in received], [self.member.id])

        self.member.name = 'Maria Alterada no Filtro'
        self.member.save(update_fields=['name'])
        received = client.get(
            '/api/accounts/members/', {'card_status': 'received'}
        ).json()
        resend = client.get(
            '/api/accounts/members/', {'card_status': 'needs_resend'}
        ).json()

        self.assertEqual(received, [])
        self.assertEqual([row['id'] for row in resend], [self.member.id])

    def test_staff_relative_infers_linked_member_and_can_clear_it(self):
        linked = make_member(
            self.church,
            name='Marta Inferida',
            birth_date=date(1980, 3, 10),
            phone='(83) 95555-0011',
        )
        client = APIClient()
        client.force_authenticate(user=self.staff)

        response = client.patch(
            f'/api/accounts/members/{self.member.id}/',
            {
                'relatives': [{
                    'name': 'Marta Inferida',
                    'kinship': 'IRMAO',
                    'birth_date': '1980-03-10',
                    'phone': '(83) 95555-0011',
                }],
            },
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        relative = MemberRelative.objects.get(
            member=self.member,
            name='Marta Inferida',
        )
        self.assertEqual(relative.linked_member_id, linked.id)

        # A liderança pode remover explicitamente a vinculação.
        response = client.patch(
            f'/api/accounts/members/{self.member.id}/',
            {
                'relatives': [{
                    'id': relative.id,
                    'name': 'Marta Inferida',
                    'kinship': 'IRMAO',
                    'birth_date': '1980-03-10',
                    'phone': '(83) 95555-0011',
                    'linked_member': None,
                }],
            },
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        relative.refresh_from_db()
        self.assertIsNone(relative.linked_member_id)

    def test_relative_link_can_be_created_through_staff_api(self):
        linked = make_member(
            self.church,
            name='Tio Vinculado',
            birth_date=date(1970, 1, 1),
            phone='(83) 96666-0008',
        )
        relative = MemberRelative.objects.create(
            member=self.member,
            name='Tio Vinculado',
            kinship=MemberRelative.Kinship.OUTRO,
            birth_date=date(1970, 1, 1),
            phone='(83) 96666-0008',
            linked_member=linked,
        )
        client = APIClient()
        client.force_authenticate(user=self.staff)

        response = client.post(
            reverse('member-card-link-create', args=[self.member.id]),
            {'link_type': 'RELATIVE', 'relative_id': relative.id},
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['link_type'], 'RELATIVE')
        self.assertEqual(response.json()['recipient_phone'], '(83) 96666-0008')

    def test_linked_relative_must_belong_to_same_church(self):
        other_church = make_church('Outra Igreja Reenvio')
        other_member = make_member(
            other_church,
            name='Membro de Outra Igreja',
            birth_date=date(1970, 1, 1),
            phone='(83) 95555-0007',
        )
        relative = MemberRelative.objects.create(
            member=self.member,
            name='Parente',
            kinship=MemberRelative.Kinship.OUTRO,
            phone='(83) 95555-0007',
            linked_member=other_member,
        )

        serializer = MemberRelativeSerializer(
            data={
                'name': relative.name,
                'kinship': relative.kinship,
                'phone': relative.phone,
                'linked_member': other_member.id,
            },
            context={'church': self.church},
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn('linked_member', serializer.errors)
