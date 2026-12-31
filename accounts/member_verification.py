"""Análise Cadastral: links de consulta. Nenhuma consulta é registrada.

Nada aqui consulta portais externos; o operador faz isso no próprio navegador.
"""

from django.core.validators import URLValidator
from rest_framework import serializers, viewsets
from rest_framework.exceptions import PermissionDenied

from .models import ConsultationLink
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
