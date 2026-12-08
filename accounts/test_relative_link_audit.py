"""Auditoria do vínculo de parentes sem PII (US3)."""
from datetime import date

from django.test import TestCase

from accounts.models import AuditEvent
from accounts.test_relative_links_fixtures import RelativeLinkTestMixin


class RelativeLinkAuditTests(RelativeLinkTestMixin, TestCase):
    def test_staff_relative_write_is_audited_without_pii(self):
        spouse = self.make_member(
            'João Fictício',
            birth_date=date(1988, 2, 1),
            phone='(83) 90000-0002',
        )

        response = self.patch_relatives([{
            'name': spouse.name,
            'kinship': 'CONJUGE',
            'linked_member': spouse.id,
        }])

        self.assertEqual(response.status_code, 200)
        event = AuditEvent.objects.filter(
            action=AuditEvent.Action.ACTION_PERFORMED,
            method='PATCH',
            status_code=200,
        ).latest('id')
        self.assertEqual(event.route, 'member-self-detail')
        serialized = f'{event.metadata} {event.route}'
        self.assertNotIn(spouse.name, serialized)
        self.assertNotIn(spouse.phone, serialized)
