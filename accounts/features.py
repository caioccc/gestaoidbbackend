"""Módulos habilitados por igreja (issue #30).

Guarda-se o que está DESATIVADO: igrejas e módulos novos nascem habilitados.
Painel, Configurações, Usuários e Igrejas não são desativáveis.
"""

from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Church
from .permissions import can_manage_church, is_admin

FEATURE_KEYS = (
    'calendar', 'events', 'members', 'member_reports', 'visitors', 'invites',
    'worship', 'inventory', 'minutes', 'folders', 'media', 'certificates',
    'links', 'growth_groups', 'visitation', 'prayer_requests', 'sunday_school',
    'library', 'music', 'cfo', 'treasury',
)


class ChurchFeaturesSerializer(serializers.Serializer):
    disabled_features = serializers.ListField(
        child=serializers.ChoiceField(choices=FEATURE_KEYS), allow_empty=True,
    )


class ChurchFeaturesView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        church = get_object_or_404(Church, pk=pk)
        if not (request.user.church_id == church.pk or can_manage_church(request.user, church)):
            raise PermissionDenied('Acesso restrito à sua igreja.')
        return Response({'disabled_features': church.disabled_features})

    def put(self, request, pk):
        if not is_admin(request.user):
            raise PermissionDenied('Apenas administradores gerais alteram os módulos.')
        church = get_object_or_404(Church, pk=pk)
        serializer = ChurchFeaturesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        chosen = set(serializer.validated_data['disabled_features'])
        church.disabled_features = [key for key in FEATURE_KEYS if key in chosen]
        church.save(update_fields=['disabled_features', 'updated_at'])
        return Response({'disabled_features': church.disabled_features})
