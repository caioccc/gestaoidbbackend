"""Análise Cadastral do membro: conferência, auditoria e links de consulta.

Nada aqui consulta portais externos; o operador faz isso no próprio navegador.
"""

from datetime import timedelta

from django.core.validators import URLValidator
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    ChurchMembership,
    ConsultationLink,
    Member,
    MemberVerification,
    MemberVerificationLog,
)
from .permissions import IsChurchRole

# ADMIN_TECNICO entra pela paridade com PASTOR em IsChurchRole
CanVerify = IsChurchRole('PASTOR', 'SECRETARIA')

DEFAULT_LINKS = [
    ('CPF', 'Situação cadastral do CPF (Receita Federal)', 'Pede CPF e data de nascimento.',
     'https://servicos.receita.fazenda.gov.br/Servicos/CPF/ConsultaSituacao/ConsultaPublica.asp'),
    ('ANTECEDENTES', 'Antecedentes criminais (Polícia Federal)', 'Emite a certidão federal.',
     'https://www.gov.br/pt-br/servicos/emitir-certidao-de-antecedentes-criminais'),
    ('ANTECEDENTES', 'Certidão criminal (Justiça Federal)', 'Emitida pelo tribunal da região.',
     'https://www.cjf.jus.br/cjf/certidao-negativa'),
    ('ANTECEDENTES', 'Mandados de prisão (BNMP/CNJ)',
     'Mandados sigilosos não aparecem. Confira homônimos.',
     'https://portalbnmp.cnj.jus.br'),
]
STATE_LINKS = {
    'PB': [('ANTECEDENTES', 'Antecedentes criminais (Polícia Civil da Paraíba)',
           'Pede nome, data de nascimento, CPF e nome da mãe.',
           'https://www.policiacivil.pb.gov.br/servicos/certidao-de-antecedentes-criminais'),
           ('ANTECEDENTES', 'Certidão criminal (Tribunal de Justiça da Paraíba)',
            'Sistema CERTO do TJPB.',
            'https://app.tjpb.jus.br/certo/paginas/publico/solicitarCertidao.jsf')],
}


def _church_of(user):
    if user.church is None:
        raise PermissionDenied('Você não tem uma igreja ativa.')
    return user.church


class ConsultationLinkSerializer(serializers.ModelSerializer):
    url = serializers.CharField(
        max_length=500, validators=[URLValidator(schemes=['http', 'https'])],
    )

    class Meta:
        model = ConsultationLink
        fields = ['id', 'category', 'title', 'description', 'url', 'is_active']


class ConsultationLinkViewSet(viewsets.ModelViewSet):
    serializer_class = ConsultationLinkSerializer
    permission_classes = [CanVerify]
    pagination_class = None

    def get_queryset(self):
        church = _church_of(self.request.user)
        queryset = ConsultationLink.objects.filter(church=church)
        # Semeia os portais oficiais no primeiro acesso da igreja
        if self.action == 'list' and not queryset.exists():
            links = DEFAULT_LINKS + STATE_LINKS.get(church.state, [])
            ConsultationLink.objects.bulk_create([
                ConsultationLink(church=church, category=c, title=t, description=d, url=u)
                for c, t, d, u in links
            ])
        return queryset

    def perform_create(self, serializer):
        serializer.save(church=_church_of(self.request.user))


class VerificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = MemberVerification
        fields = [
            'status', 'basic_data_checked', 'cpf_checked', 'records_checked',
            'records_checked_on', 'notes', 'updated_at',
        ]
        read_only_fields = ['updated_at']


class MemberVerificationView(APIView):
    permission_classes = [CanVerify]

    def _member(self, request, pk):
        return get_object_or_404(
            Member, pk=pk, church=_church_of(request.user), is_sentinel=False,
        )

    def _log(self, member, user, action, summary=''):
        role = user.get_role_for(member.church)
        MemberVerificationLog.objects.create(
            member=member, actor=user, action=action, summary=summary,
            actor_role=ChurchMembership.Role(role).label if role else '',
        )

    def _payload(self, member):
        verification = MemberVerification.objects.filter(member=member).first()
        data = VerificationSerializer(verification or MemberVerification()).data
        data['history'] = [
            {
                'id': log.id,
                'actor_name': (log.actor.name or log.actor.email)
                if log.actor else '',
                'actor_role': log.actor_role,
                'action': log.action,
                'summary': log.summary,
                'created_at': log.created_at.isoformat(),
            }
            for log in member.verification_logs.select_related('actor')[:30]
        ]
        return data

    def get(self, request, pk):
        member = self._member(request, pk)
        recent = timezone.now() - timedelta(hours=1)
        # Uma consulta por pessoa por hora basta para a auditoria
        if not member.verification_logs.filter(
            actor=request.user, action='VIEW', created_at__gte=recent,
        ).exists():
            self._log(member, request.user, 'VIEW')
        return Response(self._payload(member))

    def put(self, request, pk):
        member = self._member(request, pk)
        verification = MemberVerification.objects.filter(member=member).first()
        serializer = VerificationSerializer(verification, data=request.data)
        serializer.is_valid(raise_exception=True)
        saved = serializer.save(member=member)
        checked = [
            label for field, label in (
                ('basic_data_checked', 'Dados básicos'),
                ('cpf_checked', 'CPF'),
                ('records_checked', 'Antecedentes'),
            ) if getattr(saved, field)
        ]
        self._log(
            member, request.user, 'SAVE',
            f'{saved.get_status_display()}: {", ".join(checked) or "nenhum item"}',
        )
        return Response(self._payload(member))
