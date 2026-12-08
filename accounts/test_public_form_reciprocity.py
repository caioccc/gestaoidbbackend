"""Formulário público: reciprocidade sem expor o membro vinculado (US3)."""
from datetime import date

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import Member, MemberRelative, MemberSubmission
from accounts.test_relative_links_fixtures import RelativeLinkTestMixin


class PublicFormReciprocityTests(RelativeLinkTestMixin, TestCase):
    def _public_payload(self, relative, name='Ana Fictícia'):
        return {
            'data': {
                'name': name,
                'phone': '(83) 90000-0001',
                'email': '',
                'birth_date': '1990-05-10',
                'cpf': '',
                'rg': '',
                'born_in_city': 'Campina Grande',
                'born_in_state': 'PB',
                'profession': '',
                'education_level': '',
                'marital_status': '',
                'marriage_date': '',
                'father_name': '',
                'mother_name': '',
                'church_entry': 'RECONCILIACAO',
                'church_entry_other': '',
                'street': '',
                'number': '',
                'complement': '',
                'neighborhood': '',
                'city': 'Campina Grande',
                'state': 'PB',
                'cep': '',
                'notes': '',
                'relatives': [relative],
            },
        }

    def _submit_completion(self, relative):
        self.member.regenerate_form_completion_hash()
        self.member.save(update_fields=['form_completion_hash'])
        return APIClient().post(
            reverse('public-member-form', args=[self.member.form_completion_hash]),
            self._public_payload(relative),
            format='json',
        )

    def test_public_completion_links_and_reciprocates_unambiguous_kinship(self):
        linked = self.make_member(
            'João Fictício',
            birth_date=date(1988, 2, 1),
            phone='(83) 90000-0002',
        )

        response = self._submit_completion({
            'name': linked.name,
            'kinship': 'IRMAO',
            'birth_date': '1988-02-01',
            'phone': linked.phone,
        })

        self.assertEqual(response.status_code, 200)
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=linked,
        )
        self.assertEqual(relative.kinship, 'IRMAO')
        counterpart = MemberRelative.objects.get(
            member=linked, linked_member=self.member,
        )
        self.assertEqual(counterpart.kinship, 'IRMAO')

    def test_public_completion_does_not_reciprocate_ambiguous_child_link(self):
        linked = self.make_member(
            'Pedro Fictício',
            birth_date=date(2012, 3, 4),
            phone='(83) 90000-0003',
        )

        response = self._submit_completion({
            'name': linked.name,
            'kinship': 'FILHO',
            'birth_date': '2012-03-04',
            'phone': linked.phone,
        })

        self.assertEqual(response.status_code, 200)
        relative = MemberRelative.objects.get(
            member=self.member, linked_member=linked,
        )
        self.assertEqual(relative.kinship, 'FILHO')
        self.assertFalse(
            MemberRelative.objects.filter(
                member=linked, linked_member=self.member,
            ).exists()
        )

    def test_public_prefill_does_not_expose_the_linked_member(self):
        linked = self.make_member(
            'João Fictício',
            birth_date=date(1988, 2, 1),
            phone='(83) 90000-0002',
        )
        MemberRelative.objects.create(
            member=self.member,
            name=linked.name,
            kinship=MemberRelative.Kinship.CONJUGE,
            birth_date=linked.birth_date,
            phone=linked.phone,
            linked_member=linked,
        )
        self.member.regenerate_form_completion_hash()
        self.member.save(update_fields=['form_completion_hash'])

        response = APIClient().get(
            reverse('public-member-form', args=[self.member.form_completion_hash]),
        )

        self.assertEqual(response.status_code, 200)
        relative = response.json()['prefill']['relatives'][0]
        self.assertNotIn('linked_member', relative)
        self.assertNotIn('linked_member_name', relative)
        self.assertNotIn('linked_reciprocal_kinship', relative)

    def test_approved_candidate_reciprocates_inferred_link(self):
        linked = self.make_member(
            'João Fictício',
            birth_date=date(1988, 2, 1),
            phone='(83) 90000-0002',
        )
        church_hash = self.church.ensure_member_form_hash()
        self.church.save(update_fields=['member_form_hash'])

        response = APIClient().post(
            reverse('public-member-form', args=[church_hash]),
            self._public_payload(
                {
                    'name': linked.name,
                    'kinship': 'IRMAO',
                    'birth_date': '1988-02-01',
                    'phone': linked.phone,
                },
                name='Candidato Fictício',
            ),
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        submission = MemberSubmission.objects.get(pk=response.json()['id'])
        approval = self.client.post(
            reverse('member-submission-review', args=[submission.pk]),
            {'action': 'approve'},
            format='json',
        )

        self.assertEqual(approval.status_code, 200)
        created = Member.objects.get(name='Candidato Fictício')
        relative = MemberRelative.objects.get(
            member=created, linked_member=linked,
        )
        self.assertEqual(relative.kinship, 'IRMAO')
        counterpart = MemberRelative.objects.get(
            member=linked, linked_member=created,
        )
        self.assertEqual(counterpart.kinship, 'IRMAO')
