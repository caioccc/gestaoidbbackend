"""Testes da biblioteca de mídias."""
from datetime import date

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from accounts.models import Church, ChurchMembership, Member, User
from boletim.models import FolderCulto

from .models import MediaAsset


def _png(name='imagem.png'):
    return SimpleUploadedFile(
        name,
        b'\x89PNG\r\n\x1a\nfake-image-bytes',
        content_type='image/png',
    )


class BaseMediaTestCase(APITestCase):
    def setUp(self):
        self.church = Church.objects.create(
            name='Igreja Teste',
            church_type=Church.ChurchType.INDEPENDENT,
            status='ACTIVE',
            is_approved=True,
            city='Campina Grande',
            state='PB',
        )
        self.other = Church.objects.create(
            name='Outra Igreja',
            church_type=Church.ChurchType.INDEPENDENT,
            status='ACTIVE',
            is_approved=True,
            city='João Pessoa',
            state='PB',
        )
        self.user = self._user('sec@teste.com', ChurchMembership.Role.SECRETARIA)

    def _user(self, email, role=None, church=None, is_staff=False):
        user = User.objects.create(
            email=email,
            name='Usuário',
            church=church or self.church,
            is_staff=is_staff,
            is_active=True,
        )
        user.set_password('S3nh@segura')
        user.save(update_fields=['password'])
        if role is not None:
            ChurchMembership.objects.create(
                user=user, church=church or self.church, role=role,
            )
        return user

    def _client(self, user=None):
        client = APIClient()
        client.force_authenticate(user=user or self.user)
        return client

    def _create_asset(self, church=None, name='biblioteca.png'):
        asset = MediaAsset.objects.create(
            church=church or self.church,
            file=_png(name),
            original_name=name,
            mime_type='image/png',
            size=10,
            kind=MediaAsset.Kind.IMAGE,
            created_by=self.user,
        )
        return asset


class MediaAssetListTests(BaseMediaTestCase):
    def test_upload_and_list_library_asset(self):
        resp = self._client().post(
            reverse('media-asset-list'),
            {'file': _png('novo-logo.png')},
            format='multipart',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(resp.data['name'], 'novo-logo.png')
        self.assertEqual(resp.data['kind'], 'IMAGE')
        self.assertTrue(resp.data['can_delete'])

        listing = self._client().get(reverse('media-asset-list'))
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(len(listing.data['results']), 1)
        self.assertEqual(listing.data['results'][0]['id'], resp.data['id'])

    def test_aggregates_church_logo_and_excludes_member_photos(self):
        self.church.logo = _png('logo-igreja.png')
        self.church.save(update_fields=['logo'])
        member = Member.objects.create(
            church=self.church,
            name='Membro Teste',
            photo=_png('foto-membro.png'),
        )
        self.assertTrue(member.pk)

        resp = self._client().get(reverse('media-asset-list'))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        urls = [item['url'] for item in resp.data['results']]
        sources = [item['source'] for item in resp.data['results']]
        self.assertIn('church', sources)
        self.assertNotIn('foto-membro.png', ' '.join(urls))
        self.assertFalse(any(item['source'] == 'member' for item in resp.data['results']))

    def test_does_not_leak_other_church_assets(self):
        self._create_asset(church=self.other, name='outra.png')
        resp = self._client().get(reverse('media-asset-list'))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['results'], [])

    def test_search_kind_filter_and_pagination(self):
        self._create_asset(name='logo-a.png')
        MediaAsset.objects.create(
            church=self.church,
            file=SimpleUploadedFile('doc.pdf', b'%PDF-1.4 fake', content_type='application/pdf'),
            original_name='documento.pdf',
            mime_type='application/pdf',
            size=10,
            kind=MediaAsset.Kind.FILE,
            created_by=self.user,
        )
        client = self._client()

        found = client.get(reverse('media-asset-list'), {'search': 'logo'})
        self.assertEqual(len(found.data['results']), 1)

        files = client.get(reverse('media-asset-list'), {'kind': 'FILE'})
        self.assertEqual(len(files.data['results']), 1)
        self.assertEqual(files.data['results'][0]['name'], 'documento.pdf')

        paged = client.get(reverse('media-asset-list'), {'paginate': '1', 'page_size': 1})
        self.assertEqual(paged.status_code, status.HTTP_200_OK)
        self.assertEqual(paged.data['count'], 2)
        self.assertEqual(len(paged.data['results']), 1)


class MediaAssetDeleteTests(BaseMediaTestCase):
    def test_delete_own_upload(self):
        asset = self._create_asset()
        resp = self._client().delete(reverse('media-asset-detail', args=[asset.pk]))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(MediaAsset.objects.filter(pk=asset.pk).exists())

    def test_cannot_delete_other_church_asset(self):
        asset = self._create_asset(church=self.other, name='outra.png')
        resp = self._client().delete(reverse('media-asset-detail', args=[asset.pk]))
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_cannot_delete_aggregated_id(self):
        resp = self._client().delete(
            reverse('media-asset-detail', args=['agg-1234567890abcdef']),
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_cannot_delete_asset_referenced_by_folder(self):
        asset = self._create_asset()
        FolderCulto.objects.create(
            church=self.church,
            title='Folder Teste',
            reference_start=date(2026, 1, 1),
            reference_end=date(2026, 1, 31),
            cover_logo=asset.storage_name,
        )
        resp = self._client().delete(reverse('media-asset-detail', args=[asset.pk]))
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertTrue(MediaAsset.objects.filter(pk=asset.pk).exists())


class FolderMediaReuseTests(BaseMediaTestCase):
    def test_folder_references_library_asset_without_duplicating(self):
        asset = self._create_asset()
        payload = {
            'tipo': 'SEMANAL',
            'title': 'Folder com mídia da biblioteca',
            'cover_template': 1,
            'reference_start': '2026-02-01',
            'reference_end': '2026-02-07',
            'cover_logo': asset.url,
        }
        resp = self._client().post(
            reverse('folder-list'), payload, format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        folder = FolderCulto.objects.get(pk=resp.data['id'])
        self.assertEqual(folder.cover_logo.name, asset.storage_name)
        self.assertEqual(MediaAsset.objects.filter(church=self.church).count(), 1)

    def test_folder_references_public_logo(self):
        payload = {
            'tipo': 'SEMANAL',
            'title': 'Folder com logo publica',
            'cover_template': 1,
            'reference_start': '2026-02-08',
            'reference_end': '2026-02-14',
            'cover_logo': '/logos/logo%20publica.png',
        }
        resp = self._client().post(
            reverse('folder-list'), payload, format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        folder = FolderCulto.objects.get(pk=resp.data['id'])
        self.assertEqual(
            folder.cover_logo.name,
            'public:/logos/logo publica.png',
        )
        self.assertEqual(resp.data['cover_logo'], '/logos/logo%20publica.png')

    def test_folder_rejects_unknown_url(self):
        payload = {
            'tipo': 'SEMANAL',
            'title': 'Folder com URL desconhecida',
            'cover_template': 1,
            'reference_start': '2026-03-01',
            'reference_end': '2026-03-07',
            'cover_logo': 'https://exemplo.com/nao-existe.png',
        }
        resp = self._client().post(
            reverse('folder-list'), payload, format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('cover_logo', resp.data)
