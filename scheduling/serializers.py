"""Serializers do módulo de escalas.

O serializer-base garante que nada seja lido ou gravado fora da igreja ativa.
Serializers concretos das histórias herdam dele e declaram apenas os campos.
Os serializers de saída abaixo documentam o contrato da US1 e transformam os
dicionários calculados pelos serviços; eles não expõem telefone, e-mail, CPF
nem motivo de ausência.
"""
from rest_framework import serializers

from accounts.models import Member

from scheduling.exceptions import ActiveChurchRequired
from scheduling.models import (
    Activity,
    ActivityDepartment,
    ActivityPosition,
    ActivityServiceRole,
    Collaborator,
    CollaboratorFunction,
    Department,
    DepartmentFunction,
    DepartmentRole,
    LegacyAssignment,
    LegacyScale,
    Participation,
    Scale,
    ScaleSection,
    SchedulingSettings,
    Sector,
    SectorRole,
    Team,
    TeamRole,
)
from scheduling.services import service_roles as service_role_service


def get_active_church(request):
    """Igreja ativa do usuário autenticado; erro de negócio se não houver."""
    user = getattr(request, 'user', None)
    church = getattr(user, 'church', None)
    if church is None:
        raise ActiveChurchRequired()
    return church


class ChurchScopedModelSerializer(serializers.ModelSerializer):
    """ModelSerializer que valida e injeta a igreja ativa.

    - `church` nunca é obrigatório no payload: o servidor usa a igreja ativa.
    - Tentar gravar em outra igreja é recusado com 400.
    - A injeção ocorre em `to_internal_value` porque os validators de
      unicidade (ex.: `UniqueConstraint(church, name)`) rodam antes de
      `validate` e precisam enxergar a igreja.
    """

    def get_fields(self):
        fields = super().get_fields()
        if 'church' in fields:
            fields['church'].required = False
        return fields

    def to_internal_value(self, data):
        attrs = super().to_internal_value(data)
        request = self.context.get('request')
        if request is None:
            return attrs

        church = get_active_church(request)
        model = getattr(self.Meta, 'model', None)
        if model is None or not any(
            field.name == 'church' for field in model._meta.fields
        ):
            return attrs

        if 'church' in attrs and attrs['church'] != church:
            raise serializers.ValidationError({
                'church': 'A igreja informada não é a igreja ativa.',
            })
        attrs['church'] = church
        return attrs


# --------------------------------------------------------------------------- #
# Saída da visão mensal (US1)
# --------------------------------------------------------------------------- #
class CoverageSummarySerializer(serializers.Serializer):
    required = serializers.IntegerField(min_value=0)
    filled = serializers.IntegerField(min_value=0)
    confirmed = serializers.IntegerField(min_value=0)
    pending_confirmation = serializers.IntegerField(min_value=0)


class PendingAcknowledgmentSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    active = serializers.BooleanField()
    acknowledged_by_name = serializers.CharField(allow_blank=True)
    acknowledged_at = serializers.CharField(allow_null=True)
    reason_category = serializers.CharField(allow_blank=True)
    invalidated_at = serializers.CharField(allow_null=True)
    invalidated_reason = serializers.CharField(allow_blank=True)
    undone_at = serializers.CharField(
        allow_null=True, required=False, default=None,
    )
    scope_department = serializers.IntegerField(
        allow_null=True, required=False, default=None,
    )


class OverviewPositionPersonSerializer(serializers.Serializer):
    participation = serializers.IntegerField(allow_null=True, required=False)
    name = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    display_state = serializers.CharField(allow_blank=True)
    display_state_label = serializers.CharField(allow_blank=True)
    can_update_status = serializers.BooleanField(required=False)


class GroupOrderSerializer(serializers.Serializer):
    team = serializers.IntegerField(allow_null=True, required=False)
    team_name = serializers.CharField(allow_blank=True)
    order = serializers.IntegerField(min_value=1)


class OverviewPositionSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    function = serializers.CharField()
    team = serializers.CharField(allow_blank=True)
    team_id = serializers.IntegerField(allow_null=True, required=False)
    required = serializers.IntegerField(min_value=0)
    filled = serializers.IntegerField(min_value=0)
    state = serializers.CharField()
    state_label = serializers.CharField()
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )
    people = OverviewPositionPersonSerializer(many=True)


class OverviewGroupAssignmentSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    team = serializers.IntegerField(allow_null=True)
    team_name = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    state = serializers.CharField()
    state_label = serializers.CharField()
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )
    can_update_status = serializers.BooleanField(required=False)


class OverviewDepartmentAssignmentSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    department = serializers.IntegerField(allow_null=True)
    department_name = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    state = serializers.CharField()
    state_label = serializers.CharField()
    can_update_status = serializers.BooleanField(required=False)


class DepartmentCoverageSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    color = serializers.CharField(required=False, allow_blank=True)
    required = serializers.IntegerField(min_value=0)
    filled = serializers.IntegerField(min_value=0)
    confirmed = serializers.IntegerField(min_value=0)
    pending_confirmation = serializers.IntegerField(min_value=0, required=False)
    status = serializers.CharField()
    status_label = serializers.CharField(required=False, allow_blank=True)
    attention_details = serializers.ListField(
        child=serializers.CharField(), required=False,
    )
    positions = OverviewPositionSerializer(many=True, required=False)
    group_assignments = OverviewGroupAssignmentSerializer(
        many=True, required=False,
    )
    department_assignments = OverviewDepartmentAssignmentSerializer(
        many=True, required=False, default=list,
    )
    group_order = GroupOrderSerializer(
        many=True, required=False, default=list,
    )


class OrderItemSerializer(serializers.Serializer):
    kind = serializers.CharField()
    team = serializers.IntegerField(allow_null=True, required=False)
    service_role = serializers.IntegerField(allow_null=True, required=False)
    name = serializers.CharField(allow_blank=True)
    order = serializers.IntegerField(min_value=1)


class ServiceRolePersonSerializer(serializers.Serializer):
    id = serializers.IntegerField(allow_null=True, required=False)
    member = serializers.IntegerField(allow_null=True, required=False)
    member_name = serializers.CharField(allow_blank=True, required=False)
    manual_name = serializers.CharField(allow_blank=True, required=False)
    name = serializers.CharField(allow_blank=True, required=False)
    is_visitor = serializers.BooleanField(required=False, default=False)
    member_photo_url = serializers.CharField(
        allow_null=True, required=False,
    )


class OverviewServiceRoleSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    person = serializers.CharField(allow_blank=True)
    has_responsible = serializers.BooleanField(required=False)
    is_visitor = serializers.BooleanField(required=False, default=False)
    in_worship_order = serializers.BooleanField(required=False, default=True)
    member_photo_url = serializers.CharField(
        allow_null=True, required=False,
    )
    assigned_member_photo_url = serializers.CharField(
        allow_null=True, required=False,
    )
    department_color = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    target_type = serializers.CharField()
    department_name = serializers.CharField(allow_blank=True)
    assigned_member_name = serializers.CharField(allow_blank=True)
    assigned_manual_name = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    notes = serializers.CharField(allow_blank=True, required=False)
    people = ServiceRolePersonSerializer(
        many=True, required=False, default=list,
    )
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )


class OverviewActivitySerializer(serializers.Serializer):
    id = serializers.IntegerField()
    date = serializers.CharField()
    start_time = serializers.CharField(allow_null=True)
    end_time = serializers.CharField(allow_null=True)
    title = serializers.CharField()
    category = serializers.CharField(allow_blank=True)
    requires_scale = serializers.BooleanField()
    has_occurred = serializers.BooleanField(required=False, default=False)
    status = serializers.CharField()
    status_label = serializers.CharField()
    coverage = CoverageSummarySerializer()
    departments = DepartmentCoverageSerializer(many=True)
    service_roles = OverviewServiceRoleSerializer(many=True, required=False)
    order_items = OrderItemSerializer(many=True, required=False)
    pending_acknowledgment = PendingAcknowledgmentSerializer(
        required=False, allow_null=True, default=None,
    )
    can_acknowledge_pending = serializers.BooleanField(required=False)
    attention = serializers.ListField(child=serializers.CharField())
    updated_at = serializers.CharField(allow_null=True)
    source = serializers.CharField(required=False)
    lifecycle = serializers.CharField(required=False)
    location = serializers.CharField(required=False, allow_blank=True)
    description = serializers.CharField(required=False, allow_blank=True)


class OverviewSummarySerializer(serializers.Serializer):
    activities = serializers.IntegerField(min_value=0)
    attention = serializers.IntegerField(min_value=0)
    ready = serializers.IntegerField(min_value=0)


class SchedulingScopeSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=['church', 'department'])
    department = serializers.IntegerField(allow_null=True)
    department_name = serializers.CharField(
        allow_null=True, required=False,
    )


class OverviewSerializer(serializers.Serializer):
    month = serializers.CharField()
    scope = SchedulingScopeSerializer()
    version = serializers.IntegerField(min_value=0)
    updated_at = serializers.CharField(allow_null=True)
    summary = OverviewSummarySerializer()
    activities = OverviewActivitySerializer(many=True)


# --------------------------------------------------------------------------- #
# Detalhe da atividade
# --------------------------------------------------------------------------- #
class ParticipationPersonSerializer(serializers.Serializer):
    participation = serializers.IntegerField()
    name = serializers.CharField()
    photo_url = serializers.CharField(allow_null=True, required=False)
    status = serializers.CharField()
    status_label = serializers.CharField()
    source = serializers.CharField()
    can_update_status = serializers.BooleanField(required=False)
    substituted_by_name = serializers.CharField(
        allow_blank=True, required=False,
    )
    replaces_name = serializers.CharField(
        allow_blank=True, required=False,
    )


class ActivityPositionDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    function = serializers.CharField()
    team = serializers.CharField(allow_blank=True)
    team_id = serializers.IntegerField(allow_null=True, required=False)
    required = serializers.IntegerField(min_value=0)
    filled = serializers.IntegerField(min_value=0)
    confirmed = serializers.IntegerField(min_value=0)
    state = serializers.CharField()
    state_label = serializers.CharField()
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )
    people = ParticipationPersonSerializer(many=True)


class ActivityGroupAssignmentDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    team = serializers.IntegerField(allow_null=True)
    team_name = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    state = serializers.CharField()
    state_label = serializers.CharField()
    source = serializers.CharField()
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )
    can_update_status = serializers.BooleanField(required=False)


class ActivityDepartmentAssignmentDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    department = serializers.IntegerField(allow_null=True)
    department_name = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    state = serializers.CharField()
    state_label = serializers.CharField()
    source = serializers.CharField()
    can_update_status = serializers.BooleanField(required=False)


class ActivityDepartmentDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    color = serializers.CharField(required=False, allow_blank=True)
    required = serializers.IntegerField(min_value=0)
    filled = serializers.IntegerField(min_value=0)
    confirmed = serializers.IntegerField(min_value=0)
    pending_confirmation = serializers.IntegerField(min_value=0)
    status = serializers.CharField()
    status_label = serializers.CharField()
    attention = serializers.ListField(child=serializers.CharField())
    attention_details = serializers.ListField(
        child=serializers.CharField(), required=False,
    )
    positions = ActivityPositionDetailSerializer(many=True)
    group_assignments = ActivityGroupAssignmentDetailSerializer(
        many=True, required=False, default=list,
    )
    department_assignments = ActivityDepartmentAssignmentDetailSerializer(
        many=True, required=False, default=list,
    )
    group_order = GroupOrderSerializer(
        many=True, required=False, default=list,
    )


class ActivityServiceRoleSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    person = serializers.CharField(allow_blank=True)
    has_responsible = serializers.BooleanField(required=False)
    is_visitor = serializers.BooleanField(required=False, default=False)
    in_worship_order = serializers.BooleanField(required=False, default=True)
    member_photo_url = serializers.CharField(
        allow_null=True, required=False,
    )
    assigned_member_photo_url = serializers.CharField(
        allow_null=True, required=False,
    )
    department_color = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    target_type = serializers.CharField(allow_blank=True)
    department_name = serializers.CharField(allow_blank=True)
    assigned_member_name = serializers.CharField(allow_blank=True)
    assigned_manual_name = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    member_id = serializers.IntegerField(allow_null=True, required=False)
    team_id = serializers.IntegerField(allow_null=True, required=False)
    team_name = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    department_id = serializers.IntegerField(allow_null=True, required=False)
    assigned_member_id = serializers.IntegerField(
        allow_null=True, required=False,
    )
    manual_name = serializers.CharField(allow_blank=True, required=False)
    notes = serializers.CharField(allow_blank=True, required=False)
    people = ServiceRolePersonSerializer(
        many=True, required=False, default=list,
    )
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )


class ActivityScaleInfoSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    version = serializers.IntegerField(min_value=0)
    published_at = serializers.CharField(allow_null=True)
    updated_at = serializers.CharField(allow_null=True)


class ActivityDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    date = serializers.CharField()
    start_time = serializers.CharField(allow_null=True)
    end_time = serializers.CharField(allow_null=True)
    title = serializers.CharField()
    category = serializers.CharField(allow_blank=True)
    location = serializers.CharField(allow_blank=True)
    description = serializers.CharField(allow_blank=True)
    requires_scale = serializers.BooleanField()
    source = serializers.CharField()
    lifecycle = serializers.CharField()
    has_occurred = serializers.BooleanField(required=False, default=False)
    status = serializers.CharField()
    status_label = serializers.CharField()
    coverage = CoverageSummarySerializer()
    departments = ActivityDepartmentDetailSerializer(many=True)
    service_roles = ActivityServiceRoleSerializer(many=True)
    order_items = OrderItemSerializer(many=True, required=False)
    scale = ActivityScaleInfoSerializer(allow_null=True)
    pending_acknowledgment = PendingAcknowledgmentSerializer(
        required=False, allow_null=True, default=None,
    )
    can_acknowledge_pending = serializers.BooleanField(required=False)
    attention = serializers.ListField(child=serializers.CharField())
    updated_at = serializers.CharField(allow_null=True)
    can_manage = serializers.BooleanField(required=False)
    can_manage_scale = serializers.BooleanField(required=False)
    can_manage_all_scale = serializers.BooleanField(required=False)
    can_manage_service_roles = serializers.BooleanField(required=False)
    can_reorder_groups = serializers.BooleanField(required=False)


class PendingAcknowledgmentWriteSerializer(serializers.Serializer):
    reason_category = serializers.ChoiceField(
        choices=['NO_SUBSTITUTE', 'TEAM_REORGANIZED'],
        allow_blank=True,
        required=False,
        default='',
    )
    undo = serializers.BooleanField(required=False, default=False)


class PendingAcknowledgmentResponseSerializer(serializers.Serializer):
    activity = ActivityDetailSerializer()
    pending_acknowledgment = PendingAcknowledgmentSerializer(
        allow_null=True,
    )
    version = serializers.IntegerField(min_value=0)


# --------------------------------------------------------------------------- #
# Exportação mensal
# --------------------------------------------------------------------------- #
class ExportPositionPersonSerializer(serializers.Serializer):
    name = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    display_state = serializers.CharField(allow_blank=True)
    display_state_label = serializers.CharField(allow_blank=True)


class ExportPositionSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False)
    function = serializers.CharField()
    team = serializers.CharField(allow_blank=True)
    team_id = serializers.IntegerField(allow_null=True, required=False)
    state = serializers.CharField()
    state_label = serializers.CharField()
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )
    line = serializers.CharField()
    people = ExportPositionPersonSerializer(many=True)
    open_count = serializers.IntegerField(
        min_value=0, required=False, default=0,
    )


class ExportGroupAssignmentSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False)
    team = serializers.CharField(allow_blank=True)
    team_id = serializers.IntegerField(allow_null=True, required=False)
    team_name = serializers.CharField()
    status = serializers.CharField()
    state = serializers.CharField()
    state_label = serializers.CharField()
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )
    line = serializers.CharField()


class ExportDepartmentAssignmentSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False)
    department = serializers.CharField(allow_blank=True)
    department_name = serializers.CharField()
    status = serializers.CharField()
    state = serializers.CharField()
    state_label = serializers.CharField()
    line = serializers.CharField()


class ExportDepartmentSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    color = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    status = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    status_label = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    positions = ExportPositionSerializer(many=True)
    group_assignments = ExportGroupAssignmentSerializer(
        many=True, required=False, default=list,
    )
    department_assignments = ExportDepartmentAssignmentSerializer(
        many=True, required=False, default=list,
    )
    group_order = GroupOrderSerializer(
        many=True, required=False, default=list,
    )


class ExportServiceRoleSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    person = serializers.CharField(allow_blank=True)
    has_responsible = serializers.BooleanField(required=False)
    is_visitor = serializers.BooleanField(required=False, default=False)
    in_worship_order = serializers.BooleanField(required=False, default=True)
    member_photo_url = serializers.CharField(
        allow_null=True, required=False,
    )
    assigned_member_photo_url = serializers.CharField(
        allow_null=True, required=False,
    )
    department_color = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    target_type = serializers.CharField(allow_blank=True)
    department_name = serializers.CharField(allow_blank=True)
    team_id = serializers.IntegerField(
        allow_null=True, required=False,
    )
    team_name = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    department_id = serializers.IntegerField(
        allow_null=True, required=False,
    )
    assigned_member_name = serializers.CharField(allow_blank=True)
    assigned_manual_name = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    notes = serializers.CharField(allow_blank=True, required=False, default='')
    people = ServiceRolePersonSerializer(
        many=True, required=False, default=list,
    )
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )


class ExportDepartmentRefSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    color = serializers.CharField(
        allow_blank=True, required=False, default='',
    )


class ExportWorshipMomentSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=['TEAM', 'SERVICE_ROLE'])
    key = serializers.CharField()
    order = serializers.IntegerField(allow_null=True, required=False)
    team_id = serializers.IntegerField(allow_null=True, required=False)
    name = serializers.CharField(allow_blank=True, required=False)
    department = ExportDepartmentRefSerializer(required=False)
    positions = ExportPositionSerializer(
        many=True, required=False, default=list,
    )
    group_assignments = ExportGroupAssignmentSerializer(
        many=True, required=False, default=list,
    )
    role = ExportServiceRoleSerializer(required=False)

    def to_representation(self, instance):
        if instance.get('kind') == 'SERVICE_ROLE':
            return {
                'kind': 'SERVICE_ROLE',
                'key': instance['key'],
                'order': instance.get('order'),
                'role': ExportServiceRoleSerializer(
                    instance['role'],
                ).data,
            }
        return {
            'kind': 'TEAM',
            'key': instance['key'],
            'order': instance.get('order'),
            'team_id': instance.get('team_id'),
            'name': instance.get('name', ''),
            'department': ExportDepartmentRefSerializer(
                instance['department'],
            ).data,
            'positions': ExportPositionSerializer(
                instance.get('positions', []), many=True,
            ).data,
            'group_assignments': ExportGroupAssignmentSerializer(
                instance.get('group_assignments', []), many=True,
            ).data,
        }


class ExportFallbackDepartmentSerializer(serializers.Serializer):
    department = ExportDepartmentRefSerializer()
    positions = ExportPositionSerializer(many=True)
    group_assignments = ExportGroupAssignmentSerializer(
        many=True, required=False, default=list,
    )
    department_assignments = ExportDepartmentAssignmentSerializer(
        many=True, required=False, default=list,
    )


class ExportWorshipSerializer(serializers.Serializer):
    leadership_roles = ExportServiceRoleSerializer(many=True)
    other_out_of_order_roles = ExportServiceRoleSerializer(many=True)
    moments = ExportWorshipMomentSerializer(many=True)
    fallback_departments = ExportFallbackDepartmentSerializer(many=True)


class ExportActivitySerializer(serializers.Serializer):
    id = serializers.IntegerField()
    date = serializers.CharField()
    date_label = serializers.CharField()
    time_label = serializers.CharField()
    title = serializers.CharField()
    category = serializers.CharField(allow_blank=True)
    requires_scale = serializers.BooleanField()
    has_occurred = serializers.BooleanField(required=False, default=False)
    status = serializers.CharField()
    status_label = serializers.CharField()
    departments = ExportDepartmentSerializer(many=True)
    service_roles = ExportServiceRoleSerializer(many=True)
    worship = ExportWorshipSerializer()
    order_items = OrderItemSerializer(many=True, required=False)
    pending_acknowledgment = PendingAcknowledgmentSerializer(
        required=False, allow_null=True, default=None,
    )


class PdfColumnSerializer(serializers.Serializer):
    key = serializers.CharField()
    label = serializers.CharField()
    visible = serializers.BooleanField()
    order = serializers.IntegerField()


class ExportPreviewSerializer(serializers.Serializer):
    month = serializers.CharField()
    scope = SchedulingScopeSerializer()
    version = serializers.IntegerField(min_value=0)
    updated_at = serializers.CharField(allow_null=True)
    columns = PdfColumnSerializer(many=True)
    logo_url = serializers.CharField(allow_null=True, required=False)
    church_name = serializers.CharField()
    verse = serializers.CharField(allow_blank=True)
    verse_reference = serializers.CharField(allow_blank=True)
    verse_translation = serializers.CharField(allow_blank=True)
    footer_message = serializers.CharField(allow_blank=True)
    contact_text = serializers.CharField(allow_blank=True)
    official_url = serializers.CharField()
    qr_url = serializers.CharField()
    activities = ExportActivitySerializer(many=True)


# --------------------------------------------------------------------------- #
# Escrita de atividade avulsa
# --------------------------------------------------------------------------- #
class ServiceRolePersonWriteSerializer(serializers.Serializer):
    member = serializers.PrimaryKeyRelatedField(
        queryset=Member.objects.all(), required=False, allow_null=True,
    )
    manual_name = serializers.CharField(
        required=False, allow_blank=True, default='', max_length=150,
    )


class ScaleServiceRoleWriteSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False)
    name = serializers.CharField(max_length=100)
    sort_order = serializers.IntegerField(required=False, default=0)
    member = serializers.PrimaryKeyRelatedField(
        queryset=Member.objects.all(), required=False, allow_null=True,
    )
    team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.all(), required=False, allow_null=True,
    )
    team_name = serializers.CharField(
        required=False, allow_blank=True, default='',
    )
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(), required=False, allow_null=True,
    )
    assigned_member = serializers.PrimaryKeyRelatedField(
        queryset=Member.objects.all(), required=False, allow_null=True,
    )
    assigned_manual_name = serializers.CharField(
        required=False, allow_blank=True, default='', max_length=150,
    )
    manual_name = serializers.CharField(
        required=False, allow_blank=True, default='',
    )
    people = ServiceRolePersonWriteSerializer(
        many=True, required=False,
    )
    notes = serializers.CharField(
        required=False, allow_blank=True, default='',
    )
    in_worship_order = serializers.BooleanField(required=False, default=True)


class ActivityWriteSerializer(serializers.ModelSerializer):
    """Cria/edita atividades. A igreja e a origem são definidas pelo servidor."""

    date = serializers.DateField(source='occurrence_date')
    requires_scale = serializers.BooleanField(required=False, default=False)
    departments = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.filter(deleted_at__isnull=True),
        many=True,
        required=False,
        write_only=True,
    )
    service_roles = ScaleServiceRoleWriteSerializer(
        many=True, required=False, write_only=True,
    )

    class Meta:
        model = Activity
        fields = [
            'id', 'date', 'start_time', 'end_time', 'title', 'category',
            'location', 'description', 'requires_scale', 'departments',
            'service_roles',
        ]
        read_only_fields = ['id']

    def validate_departments(self, departments):
        request = self.context.get('request')
        if request is None:
            return departments
        church = get_active_church(request)
        for department in departments:
            if department.church_id != church.id:
                raise serializers.ValidationError(
                    'O departamento não pertence à igreja ativa.',
                )
        return departments

    def validate(self, attrs):
        instance = self.instance
        request = self.context.get('request')
        if (
            instance is not None
            and instance.source == Activity.Source.CALENDAR
        ):
            allowed = {
                'requires_scale', 'location', 'description', 'service_roles',
            }
            requested = set(getattr(self, 'initial_data', {}).keys())
            blocked = requested - allowed
            if blocked:
                raise serializers.ValidationError({
                    'detail': (
                        'Atividade do calendário: edite título, data e horário '
                        'no calendário da igreja. Aqui você pode ajustar apenas '
                        'escala, local e observações.'
                    ),
                })
        if instance is not None and 'departments' in attrs:
            raise serializers.ValidationError({
                'departments': (
                    'Os departamentos exigidos são definidos na montagem da '
                    'escala e não podem ser alterados por este endpoint.'
                ),
            })

        start_time = attrs.get('start_time', getattr(instance, 'start_time', None))
        end_time = attrs.get('end_time', getattr(instance, 'end_time', None))
        if start_time and end_time and end_time <= start_time:
            raise serializers.ValidationError({
                'end_time': 'O horário de fim deve ser após o início.',
            })
        if request is None:
            return attrs
        church = get_active_church(request)
        if 'service_roles' in attrs:
            attrs['service_roles'] = self._validate_service_roles(
                church, attrs.get('service_roles') or [],
            )
        return attrs

    @staticmethod
    def _validate_service_roles(church, service_roles):
        return service_role_service.validate_service_roles(
            church, service_roles,
        )

    @staticmethod
    def _sync_service_roles(activity, service_roles):
        service_role_service.sync_service_roles(activity, service_roles)

    def create(self, validated_data):
        departments = validated_data.pop('departments', [])
        service_roles = validated_data.pop('service_roles', None)
        activity = super().create(validated_data)
        for department in departments:
            ActivityDepartment.objects.get_or_create(
                activity=activity, department=department,
            )
        if service_roles is not None:
            self._sync_service_roles(activity, service_roles)
        return activity

    def update(self, instance, validated_data):
        service_roles = validated_data.pop('service_roles', None)
        activity = super().update(instance, validated_data)
        if service_roles is not None:
            self._sync_service_roles(activity, service_roles)
        return activity


# --------------------------------------------------------------------------- #
# Departamentos, equipes, funções e colaboradores (US2)
# --------------------------------------------------------------------------- #
class DepartmentTeamSerializer(serializers.ModelSerializer):
    leaders = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    leader_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, write_only=True,
    )

    class Meta:
        model = Team
        fields = [
            'id', 'department', 'name', 'is_active', 'sort_order',
            'leaders', 'can_manage', 'leader_ids',
        ]
        validators = []

    def get_leaders(self, obj):
        return [
            {
                'id': role.user_id,
                'name': role.user.name or 'Usuário sem nome',
            }
            for role in obj.roles.all()
            if role.is_active and role.user_id
        ]

    def get_can_manage(self, obj):
        from scheduling.permissions import can_manage_team
        request = self.context.get('request')
        if request is None:
            return False
        return can_manage_team(request.user, obj)

    def validate(self, attrs):
        # leader_ids é tratado pela view para permitir a checagem de escopo.
        attrs.pop('leader_ids', None)
        instance = self.instance
        department = attrs.get(
            'department', getattr(instance, 'department', None),
        )
        name = attrs.get('name', getattr(instance, 'name', ''))
        duplicate = Team.objects.filter(
            department=department, name=name,
        )
        if instance is not None:
            duplicate = duplicate.exclude(pk=instance.pk)
        duplicate = duplicate.first()
        if duplicate is not None:
            if duplicate.is_active:
                raise serializers.ValidationError({
                    'name': 'Já existe uma equipe com este nome.',
                })
            if instance is not None:
                raise serializers.ValidationError({
                    'name': (
                        'Já existe uma equipe inativa com este nome. '
                        'Reative-a em vez de renomear.'
                    ),
                })
        return attrs


class DepartmentFunctionSerializer(serializers.ModelSerializer):
    class Meta:
        model = DepartmentFunction
        fields = [
            'id', 'department', 'team', 'name',
            'is_active', 'sort_order',
            'used_in_activities', 'default_required_count',
            'rotation_enabled',
        ]
        validators = []

    def validate_default_required_count(self, value):
        if value is None or value < 1 or value > 99:
            raise serializers.ValidationError(
                'Informe entre 1 e 99 pessoas necessárias por culto.',
            )
        return value

    def validate(self, attrs):
        instance = self.instance
        department = attrs.get(
            'department', getattr(instance, 'department', None),
        )
        team = attrs.get('team', getattr(instance, 'team', None))
        if team is not None and team.department_id != department.id:
            raise serializers.ValidationError({
                'team': 'A equipe deve ser do mesmo departamento.',
            })
        name = attrs.get('name', getattr(instance, 'name', ''))
        duplicate = DepartmentFunction.objects.filter(
            department=department, name=name,
        )
        if team is None:
            duplicate = duplicate.filter(team__isnull=True)
        else:
            duplicate = duplicate.filter(team=team)
        if instance is not None:
            duplicate = duplicate.exclude(pk=instance.pk)
        duplicate = duplicate.first()
        if duplicate is not None:
            if duplicate.is_active:
                raise serializers.ValidationError({
                    'name': 'Já existe uma função com este nome.',
                })
            if instance is not None:
                raise serializers.ValidationError({
                    'name': (
                        'Já existe uma função inativa com este nome. '
                        'Reative-a em vez de renomear.'
                    ),
                })
        return attrs


class CollaboratorFunctionReadSerializer(serializers.ModelSerializer):
    function_name = serializers.CharField(
        source='function.name', read_only=True,
    )

    class Meta:
        model = CollaboratorFunction
        fields = [
            'id', 'function', 'function_name', 'is_primary', 'is_active',
            'in_rotation', 'notes',
        ]


class CollaboratorFunctionWriteSerializer(serializers.Serializer):
    function = serializers.PrimaryKeyRelatedField(
        queryset=DepartmentFunction.objects.all(),
    )
    is_primary = serializers.BooleanField(required=False, default=False)
    in_rotation = serializers.BooleanField(required=False)
    notes = serializers.CharField(
        required=False, allow_blank=True, default='',
    )


class CollaboratorSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    has_account = serializers.SerializerMethodField()
    photo_url = serializers.SerializerMethodField()
    manual_phone = serializers.SerializerMethodField()
    team_name = serializers.SerializerMethodField()
    functions = CollaboratorFunctionReadSerializer(many=True, read_only=True)

    class Meta:
        model = Collaborator
        fields = [
            'id', 'department', 'team', 'team_name', 'member', 'name',
            'manual_name', 'manual_phone', 'source', 'has_account',
            'is_active', 'photo_url', 'functions', 'joined_at', 'left_at',
        ]

    def get_team_name(self, obj):
        return obj.team.name if obj.team_id else None

    def get_name(self, obj):
        return obj.member.name if obj.member_id else obj.manual_name

    def get_has_account(self, obj):
        return bool(obj.member_id and obj.member.user_id)

    def get_photo_url(self, obj):
        if not obj.member_id or not obj.member.photo:
            return None
        try:
            return obj.member.photo.url
        except Exception:  # noqa: BLE001 - storage indisponível
            return None

    def get_manual_phone(self, obj):
        """Telefone manual só para quem pode gerir o departamento."""
        from scheduling.permissions import can_manage_schedule
        request = self.context.get('request')
        if request is None or not can_manage_schedule(
            request.user, obj.department,
        ):
            return ''
        return obj.manual_phone


class CollaboratorWriteSerializer(serializers.Serializer):
    member = serializers.PrimaryKeyRelatedField(
        queryset=Member.objects.all(),
        required=False,
        allow_null=True,
    )
    manual_name = serializers.CharField(
        required=False, allow_blank=True, default='',
    )
    manual_phone = serializers.CharField(
        required=False, allow_blank=True, default='',
    )
    team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.all(),
        required=False,
        allow_null=True,
    )
    is_active = serializers.BooleanField(required=False, default=True)
    functions = CollaboratorFunctionWriteSerializer(
        many=True, required=False, default=list,
    )

    def validate(self, attrs):
        member = attrs.get('member')
        manual_name = (attrs.get('manual_name') or '').strip()
        manual_phone = (attrs.get('manual_phone') or '').strip()
        if bool(member) == bool(manual_name):
            raise serializers.ValidationError({
                'member': (
                    'Informe um membro do diretório ou um nome manual, '
                    'não ambos.'
                ),
            })
        if member is not None:
            request = self.context.get('request')
            church = get_active_church(request)
            if member.church_id != church.id:
                raise serializers.ValidationError({
                    'member': 'O membro não pertence à igreja ativa.',
                })
            if (
                member.status != Member.Status.ACTIVE
                or member.lifecycle_stage == Member.LifecycleStage.VISITOR
            ):
                raise serializers.ValidationError({
                    'member': 'Só membros ativos podem ser vinculados.',
                })
            if manual_phone:
                raise serializers.ValidationError({
                    'manual_phone': (
                        'O telefone manual só vale para cadastro manual.'
                    ),
                })
        department = self.context.get('department')
        team = attrs.get('team')
        if team is not None and department is not None:
            if team.department_id != department.id:
                raise serializers.ValidationError({
                    'team': 'O grupo deve ser do mesmo departamento.',
                })
        function_ids = [
            item['function'].id for item in attrs.get('functions') or []
        ]
        if len(set(function_ids)) != len(function_ids):
            raise serializers.ValidationError({
                'functions': 'Uma função não pode aparecer duas vezes.',
            })
        if department is not None:
            for function_id in function_ids:
                if not department.functions.filter(pk=function_id).exists():
                    raise serializers.ValidationError({
                        'functions': (
                            'A função não pertence a este departamento.'
                        ),
                    })
        return attrs


class CollaboratorUpdateSerializer(serializers.Serializer):
    manual_name = serializers.CharField(
        required=False, allow_blank=True,
    )
    manual_phone = serializers.CharField(
        required=False, allow_blank=True,
    )
    team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.all(),
        required=False,
        allow_null=True,
    )
    is_active = serializers.BooleanField(required=False)
    functions = CollaboratorFunctionWriteSerializer(
        many=True, required=False,
    )

    def validate_team(self, team):
        department = self.context.get('department')
        if team is not None and department is not None:
            if team.department_id != department.id:
                raise serializers.ValidationError(
                    'O grupo deve ser do mesmo departamento.',
                )
        return team

    def validate_functions(self, functions):
        department = self.context.get('department')
        function_ids = [item['function'].id for item in functions]
        if len(set(function_ids)) != len(function_ids):
            raise serializers.ValidationError(
                'Uma função não pode aparecer duas vezes.',
            )
        if department is not None:
            for function_id in function_ids:
                if not department.functions.filter(pk=function_id).exists():
                    raise serializers.ValidationError(
                        'A função não pertence a este departamento.',
                    )
        return functions


class DepartmentSummarySerializer(serializers.ModelSerializer):
    active = serializers.BooleanField(source='is_active', read_only=True)
    teams_count = serializers.SerializerMethodField()
    collaborators_count = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    leaders = serializers.SerializerMethodField()
    managed_team_ids = serializers.SerializerMethodField()
    ministry_areas = serializers.PrimaryKeyRelatedField(
        many=True, read_only=True,
    )

    class Meta:
        model = Department
        fields = [
            'id', 'name', 'color', 'active', 'planning_period',
            'confirmation_required',
            'sector', 'ministry_areas', 'teams_count',
            'collaborators_count', 'can_manage', 'leaders',
            'managed_team_ids',
        ]

    def get_leaders(self, obj):
        roles = [
            role for role in obj.roles.all()
            if role.is_active
            and role.role == 'LEADER'
            and role.user_id
            and role.user.name
        ]
        user_ids = [role.user_id for role in roles]
        members_by_user = {
            member.user_id: member
            for member in Member.objects.filter(
                church=obj.church, user_id__in=user_ids,
            ).only('id', 'user_id', 'photo')
        } if user_ids else {}
        request = self.context.get('request')
        return [
            {
                'id': role.user_id,
                'name': role.user.name,
                'member_id': (
                    members_by_user[role.user_id].id
                    if role.user_id in members_by_user
                    else None
                ),
                'photo_url': service_role_service.member_photo_url(
                    members_by_user.get(role.user_id), request,
                ),
            }
            for role in roles
        ]

    def get_teams_count(self, obj):
        return obj.teams.filter(is_active=True).count()

    def get_collaborators_count(self, obj):
        return obj.collaborators.filter(is_active=True).count()

    def get_can_manage(self, obj):
        from scheduling.permissions import can_manage_schedule
        request = self.context.get('request')
        if request is None:
            return False
        return can_manage_schedule(request.user, obj)

    def get_managed_team_ids(self, obj):
        from scheduling.permissions import get_managed_teams
        request = self.context.get('request')
        if request is None:
            return []
        return sorted(
            get_managed_teams(
                request.user, obj.church,
            ).filter(department=obj).values_list('id', flat=True),
        )


class DepartmentDetailSerializer(DepartmentSummarySerializer):
    teams = DepartmentTeamSerializer(many=True, read_only=True)
    functions = DepartmentFunctionSerializer(many=True, read_only=True)
    collaborators = CollaboratorSerializer(many=True, read_only=True)

    class Meta(DepartmentSummarySerializer.Meta):
        fields = [
            *DepartmentSummarySerializer.Meta.fields,
            'teams', 'functions', 'collaborators',
        ]


class DepartmentWriteSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(required=False)

    class Meta:
        model = Department
        fields = [
            'name', 'color', 'is_active', 'sector', 'planning_period',
            'confirmation_required', 'ministry_areas',
        ]

    def validate_name(self, value):
        name = (value or '').strip()
        if not name:
            raise serializers.ValidationError(
                'Informe o nome do departamento.',
            )
        request = self.context.get('request')
        church = get_active_church(request)
        candidates = Department.objects.filter(
            church=church,
            deleted_at__isnull=True,
        )
        if self.instance is not None:
            candidates = candidates.exclude(pk=self.instance.pk)
        folded = name.casefold()
        if any(
            existing.casefold() == folded
            for existing in candidates.values_list('name', flat=True)
        ):
            raise serializers.ValidationError(
                'Já existe um departamento com este nome nesta igreja.',
            )
        return name

    def validate_sector(self, sector):
        if sector is None:
            return sector
        request = self.context.get('request')
        church = get_active_church(request)
        if sector.church_id != church.id:
            raise serializers.ValidationError(
                'O setor não pertence à igreja ativa.',
            )
        return sector

    def validate_ministry_areas(self, areas):
        request = self.context.get('request')
        church = get_active_church(request)
        for area in areas:
            if area.church_id != church.id:
                raise serializers.ValidationError(
                    'A área de atuação não pertence à igreja ativa.',
                )
        return areas

    def create(self, validated_data):
        church = validated_data.pop('church')
        data = dict(validated_data)
        # Campos não informados herdam os padrões da igreja no model.
        for flag in ('confirmation_required',):
            if flag not in self.initial_data:
                data.pop(flag, None)
        areas = data.pop('ministry_areas', None)
        department = Department.objects.create(church=church, **data)
        if areas is not None:
            department.ministry_areas.set(areas)
        return department


class SectorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Sector
        fields = ['id', 'name']


# --------------------------------------------------------------------------- #
# Importação assistida e candidatos (US2)
# --------------------------------------------------------------------------- #
class ImportPreviewRequestSerializer(serializers.Serializer):
    ministry_areas = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list,
    )
    include_inactive = serializers.BooleanField(
        required=False, default=False,
    )


class ImportCommitRequestSerializer(serializers.Serializer):
    member_ids = serializers.ListField(
        child=serializers.IntegerField(), allow_empty=False,
    )
    functions_by_member = serializers.DictField(
        required=False, default=dict,
    )
    team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.all(), required=False, allow_null=True,
    )


# --------------------------------------------------------------------------- #
# Escala (US2)
# --------------------------------------------------------------------------- #
class ScaleSubstitutionWriteSerializer(serializers.Serializer):
    original = serializers.PrimaryKeyRelatedField(
        queryset=Collaborator.objects.all(),
    )
    substitute = serializers.PrimaryKeyRelatedField(
        queryset=Collaborator.objects.all(),
    )


class ScalePositionWriteSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False)
    function = serializers.PrimaryKeyRelatedField(
        queryset=DepartmentFunction.objects.all(),
    )
    team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.all(), required=False, allow_null=True,
    )
    required_count = serializers.IntegerField(min_value=1)
    sort_order = serializers.IntegerField(required=False, default=0)
    notes = serializers.CharField(
        required=False, allow_blank=True, default='',
    )
    collaborators = serializers.PrimaryKeyRelatedField(
        queryset=Collaborator.objects.all(),
        many=True,
        required=False,
        default=list,
    )
    substitutions = ScaleSubstitutionWriteSerializer(
        many=True, required=False, default=list,
    )


class ScaleGroupAssignmentWriteSerializer(serializers.Serializer):
    team = serializers.PrimaryKeyRelatedField(
        queryset=Team.objects.all(),
    )


class ScaleDepartmentAssignmentWriteSerializer(serializers.Serializer):
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.filter(deleted_at__isnull=True),
    )


class ScaleDepartmentWriteSerializer(serializers.Serializer):
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.filter(deleted_at__isnull=True),
    )
    notes = serializers.CharField(
        required=False, allow_blank=True, default='',
    )
    positions = ScalePositionWriteSerializer(
        many=True, required=False, default=list,
    )
    group_assignments = ScaleGroupAssignmentWriteSerializer(
        many=True, required=False, default=list,
    )
    department_assignments = ScaleDepartmentAssignmentWriteSerializer(
        many=True, required=False, default=list,
    )


class ScaleOrderItemWriteSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=['TEAM', 'SERVICE_ROLE'])
    id = serializers.IntegerField(min_value=1)


class ScaleWriteSerializer(serializers.Serializer):
    departments = ScaleDepartmentWriteSerializer(
        many=True, allow_empty=True,
    )
    service_roles = ScaleServiceRoleWriteSerializer(
        many=True, required=False,
    )
    moment_order = ScaleOrderItemWriteSerializer(
        many=True, required=False,
    )
    notes = serializers.CharField(
        required=False, allow_blank=True,
    )
    partial = serializers.BooleanField(required=False, default=False)


class ScaleParticipationSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    collaborator = serializers.IntegerField()
    collaborator_name = serializers.CharField()
    collaborator_photo = serializers.CharField(
        required=False, allow_null=True,
    )
    status = serializers.CharField()
    status_label = serializers.CharField()
    substituted_by_name = serializers.CharField(
        allow_blank=True, required=False,
    )
    replaces_name = serializers.CharField(
        allow_blank=True, required=False,
    )
    source = serializers.CharField()


class ScalePositionSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    function = serializers.IntegerField()
    function_name = serializers.CharField()
    team = serializers.IntegerField(allow_null=True)
    team_name = serializers.CharField(allow_blank=True)
    required_count = serializers.IntegerField(min_value=0)
    sort_order = serializers.IntegerField()
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )
    notes = serializers.CharField(allow_blank=True)
    participations = ScaleParticipationSerializer(many=True)


class ScaleGroupAssignmentSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    team = serializers.IntegerField(allow_null=True)
    team_name = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )
    source = serializers.CharField()


class ScaleDepartmentAssignmentSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    department = serializers.IntegerField(allow_null=True)
    department_name = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    source = serializers.CharField()


class ScaleSectionSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    department = serializers.IntegerField()
    department_name = serializers.CharField()
    notes = serializers.CharField(allow_blank=True)
    positions = ScalePositionSerializer(many=True)
    group_assignments = ScaleGroupAssignmentSerializer(
        many=True, required=False, default=list,
    )
    department_assignments = ScaleDepartmentAssignmentSerializer(
        many=True, required=False, default=list,
    )
    group_order = GroupOrderSerializer(
        many=True, required=False, default=list,
    )


class ScaleServiceRoleSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    sort_order = serializers.IntegerField()
    in_worship_order = serializers.BooleanField(required=False, default=True)
    member = serializers.IntegerField(allow_null=True)
    member_name = serializers.CharField(allow_blank=True)
    team = serializers.IntegerField(allow_null=True)
    team_name = serializers.CharField(allow_blank=True)
    department = serializers.IntegerField(allow_null=True)
    department_name = serializers.CharField(allow_blank=True)
    assigned_member = serializers.IntegerField(allow_null=True)
    assigned_member_name = serializers.CharField(allow_blank=True)
    assigned_manual_name = serializers.CharField(
        allow_blank=True, required=False, default='',
    )
    manual_name = serializers.CharField(allow_blank=True)
    notes = serializers.CharField(allow_blank=True)
    people = ServiceRolePersonSerializer(
        many=True, required=False, default=list,
    )
    presentation_order = serializers.IntegerField(
        allow_null=True, required=False,
    )


class ScaleCopySelectionSerializer(serializers.Serializer):
    team_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list,
    )
    unassigned_department_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list,
    )
    department_assignment_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list,
    )
    service_role_names = serializers.ListField(
        child=serializers.CharField(), required=False, default=list,
    )


class ScaleCopyWriteSerializer(serializers.Serializer):
    include_people = serializers.BooleanField(required=False, default=True)
    selection = ScaleCopySelectionSerializer(
        required=False, allow_null=True, default=None,
    )


class ScaleSerializer(serializers.Serializer):
    id = serializers.IntegerField(allow_null=True)
    activity = serializers.IntegerField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    version = serializers.IntegerField(min_value=0)
    published_at = serializers.CharField(allow_null=True)
    updated_at = serializers.CharField(allow_null=True)
    exists = serializers.BooleanField()
    notes = serializers.CharField(allow_blank=True)
    sections = ScaleSectionSerializer(many=True)
    service_roles = ScaleServiceRoleSerializer(many=True)
    order_items = OrderItemSerializer(many=True, required=False)
    can_manage = serializers.BooleanField()
    can_reorder_groups = serializers.BooleanField(required=False)
    warnings = serializers.ListField(
        child=serializers.CharField(), required=False,
    )
    official_url = serializers.CharField(
        required=False, allow_blank=True,
    )
    source = serializers.JSONField(required=False)
    applied = serializers.JSONField(required=False)
    skipped = serializers.JSONField(required=False)



# --------------------------------------------------------------------------- #
# Participação (confirmação pela liderança / minha escala)
# --------------------------------------------------------------------------- #
class ParticipationStatusSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    source = serializers.CharField()
    confirmed_at = serializers.CharField(allow_null=True)
    confirmed_by_name = serializers.CharField(allow_blank=True)


class MyScheduleItemSerializer(serializers.Serializer):
    participation = serializers.IntegerField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    source = serializers.CharField()
    confirmed_at = serializers.CharField(allow_null=True)
    activity = serializers.IntegerField()
    activity_title = serializers.CharField()
    date = serializers.CharField()
    start_time = serializers.CharField(allow_null=True)
    end_time = serializers.CharField(allow_null=True)
    location = serializers.CharField(allow_blank=True)
    department_name = serializers.CharField()
    function_name = serializers.CharField()
    team_name = serializers.CharField(allow_blank=True)


class GroupAssignmentStatusSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    source = serializers.CharField()
    confirmed_at = serializers.CharField(allow_null=True)
    confirmed_by_name = serializers.CharField(allow_blank=True)


class DepartmentAssignmentStatusSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    source = serializers.CharField()
    confirmed_at = serializers.CharField(allow_null=True)
    confirmed_by_name = serializers.CharField(allow_blank=True)


class GroupOrderWriteSerializer(serializers.Serializer):
    teams = serializers.ListField(
        child=serializers.IntegerField(), allow_empty=False,
    )


class GroupOrderResponseSerializer(serializers.Serializer):
    activity = serializers.IntegerField()
    version = serializers.IntegerField(min_value=0)
    group_order = GroupOrderSerializer(many=True)


class ActivityOrderWriteSerializer(serializers.Serializer):
    items = ScaleOrderItemWriteSerializer(many=True, allow_empty=False)


class ActivityOrderResponseSerializer(serializers.Serializer):
    activity = serializers.IntegerField()
    version = serializers.IntegerField(min_value=0)
    order_items = OrderItemSerializer(many=True)


class AbsenceNoticeResponseSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    created_at = serializers.CharField()
    requested_by_name = serializers.CharField(
        required=False, allow_blank=True,
    )
    owner_name = serializers.CharField(required=False, allow_blank=True)
    participation = ParticipationStatusSerializer(
        required=False, allow_null=True,
    )
    group_assignment = GroupAssignmentStatusSerializer(
        required=False, allow_null=True,
    )
    department_assignment = DepartmentAssignmentStatusSerializer(
        required=False, allow_null=True,
    )


def _iso_utc(value):
    if value is None:
        return None
    return value.isoformat().replace('+00:00', 'Z')


def _user_name(user):
    if user is None:
        return ''
    return getattr(user, 'name', '') or ''


def absence_notice_summary_payload(notice):
    """Resumo neutro do aviso; nunca inclui o texto do motivo."""
    return {
        'id': notice.id,
        'status': notice.status,
        'status_label': notice.get_status_display(),
        'reason_visibility': notice.reason_visibility,
        'has_reason': bool((notice.reason_text or '').strip()),
        'created_at': _iso_utc(notice.created_at),
        'requested_by_name': _user_name(notice.requested_by),
        'owner_name': _user_name(notice.owner),
    }


class AbsenceNoticeSerializer(serializers.Serializer):
    """Aviso de ausência sem o motivo; seguro para colegas e listagens."""

    def to_representation(self, instance):
        return absence_notice_summary_payload(instance)


class AbsenceNoticeListSerializer(serializers.Serializer):
    """Item de `GET /absence-notices/`: resumo sem motivo e com próximo passo."""

    id = serializers.IntegerField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    created_at = serializers.CharField()
    closed_at = serializers.CharField(allow_null=True, required=False)
    has_reason = serializers.BooleanField()
    next_step = serializers.CharField(allow_null=True, required=False)
    target_type = serializers.CharField()
    target_id = serializers.IntegerField()
    target_name = serializers.CharField(allow_blank=True)
    function_name = serializers.CharField(allow_blank=True, required=False)
    team_name = serializers.CharField(allow_blank=True, required=False)
    position_id = serializers.IntegerField(
        allow_null=True, required=False,
    )
    activity = serializers.IntegerField()
    activity_title = serializers.CharField()
    activity_date = serializers.CharField()
    activity_start_time = serializers.CharField(
        allow_null=True, required=False,
    )
    department = serializers.IntegerField()
    department_name = serializers.CharField()
    requested_by_name = serializers.CharField(
        allow_blank=True, required=False,
    )
    owner_name = serializers.CharField(allow_blank=True, required=False)


def absence_notice_reason_payload(notice, user, request=None):
    """Devolve o motivo somente a quem pode vê-lo, com auditoria.

    Leituras permitidas auditam `SCHEDULE_REASON_VIEWED`; negadas auditam
    `SCHEDULE_ACCESS_DENIED` e levantam `ReasonForbidden`. O texto do motivo
    nunca entra na auditoria.
    """
    from scheduling.permissions import require_reason_access

    require_reason_access(user, notice, request=request)
    return {
        'id': notice.id,
        'reason_text': notice.reason_text,
        'reason_visibility': notice.reason_visibility,
        'has_reason': bool((notice.reason_text or '').strip()),
    }


class RotationSuggestionItemSerializer(serializers.Serializer):
    """Item do rodízio: função-alvo, quantidade e exclusões do rascunho."""

    function = serializers.PrimaryKeyRelatedField(
        queryset=DepartmentFunction.objects.all(),
    )
    count = serializers.IntegerField(
        required=False, min_value=1, max_value=99, default=1,
    )
    exclude_collaborator_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False, default=list, allow_empty=True, max_length=500,
    )


class RotationSuggestionRequestSerializer(serializers.Serializer):
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(),
    )
    items = RotationSuggestionItemSerializer(
        many=True, allow_empty=True, max_length=50,
    )


# --------------------------------------------------------------------------- #
# Configurações da igreja (US5) e escopos (US6) e legado (US7)
# --------------------------------------------------------------------------- #
def settings_payload(settings):
    """Representação da configuração da igreja; nunca expõe outra igreja."""
    return {
        'pdf_columns': settings.pdf_columns or [],
        'verse': settings.verse,
        'verse_reference': settings.verse_reference,
        'verse_translation': settings.verse_translation,
        'footer_message': settings.footer_message,
        'contact_text': settings.contact_text,
        'confirmation_required_default': (
            settings.confirmation_required_default
        ),
        'updated_at': _iso_utc(settings.updated_at),
    }


class SettingsSerializer(serializers.Serializer):
    """Validação de GET/PATCH /settings/ (colunas, textos e default)."""

    pdf_columns = serializers.ListField(
        child=serializers.DictField(), required=False,
    )
    verse = serializers.CharField(
        required=False, allow_blank=True, max_length=2000,
        trim_whitespace=True,
    )
    verse_reference = serializers.CharField(
        required=False, allow_blank=True, max_length=100,
        trim_whitespace=True,
    )
    verse_translation = serializers.CharField(
        required=False, allow_blank=True, max_length=50,
        trim_whitespace=True,
    )
    footer_message = serializers.CharField(
        required=False, allow_blank=True, max_length=500,
        trim_whitespace=True,
    )
    contact_text = serializers.CharField(
        required=False, allow_blank=True, max_length=255,
        trim_whitespace=True,
    )
    confirmation_required_default = serializers.BooleanField(required=False)

    def validate_pdf_columns(self, value):
        from scheduling.services.exports import KNOWN_COLUMN_LABELS

        normalized = []
        seen = set()
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                raise serializers.ValidationError(
                    'Cada coluna do PDF deve ser um objeto.',
                )
            key = item.get('key')
            if key not in KNOWN_COLUMN_LABELS:
                raise serializers.ValidationError(
                    'Coluna do PDF inválida.',
                )
            if key in seen:
                raise serializers.ValidationError(
                    'Coluna do PDF repetida.',
                )
            seen.add(key)
            visible = item.get('visible', True)
            if not isinstance(visible, bool):
                raise serializers.ValidationError(
                    'Valor inválido para a visibilidade da coluna.',
                )
            order = item.get('order', index)
            if isinstance(order, bool) or not isinstance(order, int):
                raise serializers.ValidationError(
                    'Ordem de coluna inválida.',
                )
            normalized.append({
                'key': key,
                'label': KNOWN_COLUMN_LABELS[key],
                'visible': visible,
                'order': order,
            })
        normalized.sort(key=lambda entry: (entry['order'], entry['key']))
        return normalized


def _validate_scope_user(user, church):
    """Pessoa ativa e cadastrada na igreja ativa (vínculo ou membro)."""
    if user is None:
        raise serializers.ValidationError(
            'Pessoa inválida para a igreja ativa.',
        )
    belongs = (
        user.church_memberships.filter(church=church).exists()
        or Member.objects.filter(user=user, church=church).exists()
    )
    if not user.is_active or not belongs:
        raise serializers.ValidationError(
            'Pessoa inválida para a igreja ativa.',
        )


def _scope_user_photo_url(user_id, church_id, request):
    member = Member.objects.filter(
        user_id=user_id, church_id=church_id,
    ).only('id', 'user_id', 'photo').first()
    return service_role_service.member_photo_url(member, request)


class DepartmentRoleSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(
        source='department.name', read_only=True,
    )
    user_name = serializers.CharField(source='user.name', read_only=True)
    user_photo_url = serializers.SerializerMethodField()
    role_label = serializers.CharField(source='get_role_display', read_only=True)

    class Meta:
        model = DepartmentRole
        fields = [
            'id', 'department', 'department_name', 'user', 'user_name',
            'user_photo_url', 'role', 'role_label', 'is_active',
        ]
        read_only_fields = ['id']
        # A duplicidade é validada abaixo com mensagem humana, sem o jargão
        # do validador automático de unicidade do DRF.
        validators = []

    def get_user_photo_url(self, obj):
        return _scope_user_photo_url(
            obj.user_id, obj.department.church_id, self.context.get('request'),
        )

    def validate_department(self, value):
        church = get_active_church(self.context['request'])
        if value.church_id != church.id or value.deleted_at is not None:
            raise serializers.ValidationError(
                'Departamento inválido para a igreja ativa.',
            )
        return value

    def validate_user(self, value):
        church = get_active_church(self.context['request'])
        _validate_scope_user(value, church)
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.instance
        department = attrs.get(
            'department', instance.department if instance else None,
        )
        user = attrs.get('user', instance.user if instance else None)
        role = attrs.get('role', instance.role if instance else None)
        if department is not None and user is not None and role is not None:
            existing = DepartmentRole.objects.filter(
                department=department, user=user, role=role,
            )
            if instance is not None:
                existing = existing.exclude(pk=instance.pk)
            if existing.exists():
                raise serializers.ValidationError({
                    'role': (
                        'Esta pessoa já tem este papel neste departamento.'
                    ),
                })
        return attrs


class SectorRoleSerializer(serializers.ModelSerializer):
    sector_name = serializers.CharField(source='sector.name', read_only=True)
    user_name = serializers.CharField(source='user.name', read_only=True)
    user_photo_url = serializers.SerializerMethodField()
    role_label = serializers.CharField(source='get_role_display', read_only=True)

    class Meta:
        model = SectorRole
        fields = [
            'id', 'sector', 'sector_name', 'user', 'user_name',
            'user_photo_url', 'role', 'role_label', 'is_active',
        ]
        read_only_fields = ['id']
        # Ver DepartmentRoleSerializer: mensagem humana para duplicidade.
        validators = []

    def get_user_photo_url(self, obj):
        return _scope_user_photo_url(
            obj.user_id, obj.sector.church_id, self.context.get('request'),
        )

    def validate_sector(self, value):
        church = get_active_church(self.context['request'])
        if value.church_id != church.id:
            raise serializers.ValidationError(
                'Setor inválido para a igreja ativa.',
            )
        return value

    def validate_user(self, value):
        church = get_active_church(self.context['request'])
        _validate_scope_user(value, church)
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.instance
        sector = attrs.get('sector', instance.sector if instance else None)
        user = attrs.get('user', instance.user if instance else None)
        role = attrs.get('role', instance.role if instance else None)
        if sector is not None and user is not None and role is not None:
            existing = SectorRole.objects.filter(
                sector=sector, user=user, role=role,
            )
            if instance is not None:
                existing = existing.exclude(pk=instance.pk)
            if existing.exists():
                raise serializers.ValidationError({
                    'role': (
                        'Esta pessoa já tem este papel neste setor.'
                    ),
                })
        return attrs


class LegacyAssignmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = LegacyAssignment
        fields = [
            'id', 'ministry_name', 'role_name', 'user_name', 'status', 'notes',
        ]


class LegacyScaleSerializer(serializers.ModelSerializer):
    time = serializers.TimeField(format='%H:%M', allow_null=True)
    assignments = LegacyAssignmentSerializer(many=True, read_only=True)

    class Meta:
        model = LegacyScale
        fields = [
            'id', 'date', 'time', 'theme', 'is_published',
            'created_by_name', 'imported_at', 'assignments',
        ]
