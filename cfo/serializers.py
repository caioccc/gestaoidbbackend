"""Serializers do módulo CFO."""

from io import BytesIO

from django.db.models import Q
from django.utils import timezone
from PIL import Image
from rest_framework import serializers

from accounts import services as account_services
from accounts.validators import is_valid_cpf

from .permissions import has_church_cfo_admin, is_cfo_staff

from .models import (
    AvaliacaoCFO,
    CFOAttendance,
    CFOCertificate,
    CFOCertificateTemplate,
    CFOEnrollment,
    CFOEnrollmentDocument,
    CFOLesson,
    CFOMaterial,
    CFOMembership,
    CFONotice,
    CFONoticeRead,
    CursoCFO,
    DisciplinaCFO,
    NotaCFO,
    PoloCFO,
    TurmaCFO,
    TurmaDisciplinaCFO,
)

MAX_MATERIAL_SIZE = 20 * 1024 * 1024
ALLOWED_MATERIAL_MIME = {'application/pdf'}
ALLOWED_MATERIAL_EXTENSIONS = {'.pdf'}

MAX_ENROLLMENT_PHOTO_SIZE = 5 * 1024 * 1024
ALLOWED_ENROLLMENT_PHOTO_EXTENSIONS = {
    'image/jpeg': '.jpg',
    'image/png': '.png',
    'image/webp': '.webp',
    'image/gif': '.gif',
}


class EnrollmentPhotoField(serializers.Field):
    """Foto do aluno: aceita data URL (base64) e devolve a URL salva."""

    def to_internal_value(self, data):
        if data in (None, '', False):
            return None
        instance = getattr(self.parent, 'instance', None)
        current = account_services.cloudinary_url(getattr(instance, 'photo', None))
        if isinstance(data, str) and current and data == current:
            raise serializers.SkipField()
        if (
            not isinstance(data, str)
            or not data.startswith('data:image/')
            or len(data) > 8 * 1024 * 1024
        ):
            raise serializers.ValidationError('Envie uma imagem válida.')
        uploaded = account_services.data_url_to_file(data, 'enrollment_photo')
        if uploaded is None:
            raise serializers.ValidationError('Envie uma imagem válida.')
        content_type = (getattr(uploaded, 'content_type', '') or '').lower()
        extension = ALLOWED_ENROLLMENT_PHOTO_EXTENSIONS.get(content_type)
        if extension is None or (uploaded.size or 0) > MAX_ENROLLMENT_PHOTO_SIZE:
            raise serializers.ValidationError('Envie uma foto JPG, PNG, WEBP ou GIF de até 5 MB.')
        try:
            Image.open(BytesIO(uploaded.read())).verify()
        except Exception:
            raise serializers.ValidationError('O arquivo enviado não é uma imagem válida.')
        uploaded.seek(0)
        uploaded.name = f'enrollment_photo{extension}'
        return uploaded

    def to_representation(self, value):
        return account_services.cloudinary_url(value)


def _user_display(user):
    if user is None:
        return ''
    return getattr(user, 'name', '') or getattr(user, 'email', '')


class CFOMembershipSerializer(serializers.ModelSerializer):
    role_display = serializers.CharField(source='get_role_display', read_only=True)
    user_name = serializers.SerializerMethodField()
    member_name = serializers.CharField(source='member.name', read_only=True, default='')
    scope_polos = serializers.PrimaryKeyRelatedField(
        many=True, queryset=PoloCFO.objects.all(), required=False
    )
    scope_turmas = serializers.PrimaryKeyRelatedField(
        many=True, queryset=TurmaCFO.objects.all(), required=False
    )

    class Meta:
        model = CFOMembership
        fields = [
            'id', 'church', 'user', 'user_name', 'member', 'member_name', 'role',
            'role_display', 'scope_polos', 'scope_turmas', 'is_active',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'created_at', 'updated_at']

    def get_user_name(self, obj):
        return _user_display(obj.user)

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        user = attrs.get('user', getattr(self.instance, 'user', None))
        member = attrs.get('member', getattr(self.instance, 'member', None))
        role = attrs.get('role', getattr(self.instance, 'role', None))
        if user is None and member is not None and getattr(member, 'user_id', None):
            user = member.user
            attrs['user'] = user
        if member is None and user is not None:
            profile = getattr(user, 'member_profile', None)
            if (
                profile is not None
                and not profile.is_sentinel
                and (church is None or profile.church_id == church.id)
            ):
                member = profile
                attrs['member'] = member
        if user is None and member is None:
            raise serializers.ValidationError('Informe um usuário ou um membro.')
        if member is not None and church is not None and member.church_id != church.id:
            raise serializers.ValidationError(
                {'member': 'O membro precisa pertencer à igreja ativa.'}
            )
        if user is not None and church is not None:
            belongs_to_church = (
                user.is_staff
                or user.church_id in (None, church.id)
                or user.church_memberships.filter(church=church).exists()
            )
            if not belongs_to_church:
                raise serializers.ValidationError(
                    {'user': 'O usuário não está vinculado à igreja ativa.'}
                )
        if role in (
            CFOMembership.Role.DIRETOR_CFO,
            CFOMembership.Role.LIDER_CFO,
            CFOMembership.Role.PROFESSOR_CFO,
        ) and user is None:
            raise serializers.ValidationError(
                {
                    'member': (
                        'Este membro não possui conta de acesso vinculada. '
                        'Crie/vincule um usuário ao membro antes de atribuir este papel.'
                    )
                }
            )
        target_church = self.instance.church if self.instance is not None else church
        if (
            target_church is not None
            and role is not None
            and (user is not None or member is not None)
        ):
            dup_filter = Q()
            if user is not None:
                dup_filter |= Q(user=user)
            if member is not None:
                dup_filter |= Q(member=member)
            duplicates = CFOMembership.objects.filter(
                dup_filter, church=target_church, role=role,
            )
            if self.instance is not None:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise serializers.ValidationError({
                    'non_field_errors': [
                        'Esta pessoa já possui este papel na equipe do CFO.'
                    ],
                })
        return attrs


class PoloCFOSerializer(serializers.ModelSerializer):
    turma_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = PoloCFO
        fields = [
            'id', 'church', 'name', 'cep', 'street', 'number', 'neighborhood',
            'city', 'state', 'phone', 'notes', 'is_active', 'turma_count',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'created_at', 'updated_at']


class CursoCFOSerializer(serializers.ModelSerializer):
    level_display = serializers.CharField(source='get_level_display', read_only=True)
    turma_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = CursoCFO
        fields = [
            'id', 'church', 'name', 'level', 'level_display', 'description',
            'duration_months', 'workload_hours', 'is_active', 'turma_count',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'created_at', 'updated_at']


class TurmaCFOSerializer(serializers.ModelSerializer):
    polo_name = serializers.CharField(source='polo.name', read_only=True)
    curso_name = serializers.CharField(source='curso.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    schedule_label = serializers.CharField(read_only=True)
    enrollment_count = serializers.IntegerField(read_only=True, default=0)
    lesson_count = serializers.IntegerField(read_only=True, default=0)
    min_attendance_percent = serializers.IntegerField(min_value=0, max_value=100)

    class Meta:
        model = TurmaCFO
        fields = [
            'id', 'church', 'polo', 'polo_name', 'curso', 'curso_name', 'name',
            'start_date', 'end_date', 'weekdays', 'start_time', 'end_time',
            'min_attendance_percent', 'status', 'status_display', 'notes',
            'schedule_label', 'enrollment_count', 'lesson_count',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'created_at', 'updated_at']

    def validate_weekdays(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError('Envie uma lista de dias da semana.')
        normalized = []
        for item in value:
            try:
                day = int(item)
            except (TypeError, ValueError):
                raise serializers.ValidationError('Dia inválido.')
            if day < 0 or day > 6:
                raise serializers.ValidationError('Os dias devem estar entre 0 e 6.')
            if day not in normalized:
                normalized.append(day)
        return sorted(normalized)

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        polo = attrs.get('polo', getattr(self.instance, 'polo', None))
        curso = attrs.get('curso', getattr(self.instance, 'curso', None))
        if polo is not None and church is not None and polo.church_id != church.id:
            raise serializers.ValidationError({'polo': 'Polo de outra igreja.'})
        if curso is not None and church is not None and curso.church_id != church.id:
            raise serializers.ValidationError({'curso': 'Curso de outra igreja.'})
        start = attrs.get('start_date', getattr(self.instance, 'start_date', None))
        end = attrs.get('end_date', getattr(self.instance, 'end_date', None))
        if start and end and end < start:
            raise serializers.ValidationError(
                {'end_date': 'O término precisa ser depois do início.'}
            )
        return attrs


class DisciplinaCFOSerializer(serializers.ModelSerializer):
    curso_name = serializers.CharField(source='curso.name', read_only=True)
    offering_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = DisciplinaCFO
        fields = [
            'id', 'church', 'curso', 'curso_name', 'name', 'description',
            'workload_hours', 'is_active', 'offering_count', 'created_at',
            'updated_at',
        ]
        read_only_fields = ['church', 'created_at', 'updated_at']

    def validate_name(self, value):
        name = (value or '').strip()
        if not name:
            raise serializers.ValidationError('Informe o nome da disciplina.')
        return name

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        curso = attrs.get('curso', getattr(self.instance, 'curso', None))
        if church is not None and curso is not None and curso.church_id != church.id:
            raise serializers.ValidationError({'curso': 'Curso de outra igreja.'})
        name = attrs.get('name', getattr(self.instance, 'name', ''))
        if curso is not None and name:
            existing = DisciplinaCFO.objects.filter(
                curso=curso, name__iexact=name
            )
            if self.instance is not None:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                raise serializers.ValidationError(
                    {'name': 'Já existe uma disciplina com este nome neste curso.'}
                )
        return attrs


def _membership_display(membership):
    if membership is None:
        return ''
    if membership.member_id and membership.member:
        return membership.member.name
    if membership.user_id and membership.user:
        return getattr(membership.user, 'name', '') or membership.user.email
    return ''


class TurmaDisciplinaCFOSerializer(serializers.ModelSerializer):
    turma_name = serializers.CharField(source='turma.name', read_only=True)
    polo_name = serializers.CharField(source='turma.polo.name', read_only=True)
    curso_name = serializers.CharField(source='turma.curso.name', read_only=True)
    disciplina_name = serializers.CharField(source='disciplina.name', read_only=True)
    disciplina_workload_hours = serializers.IntegerField(
        source='disciplina.workload_hours', read_only=True, default=None
    )
    professor_name = serializers.SerializerMethodField()
    calculation_method_display = serializers.CharField(
        source='get_calculation_method_display', read_only=True
    )
    assessment_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = TurmaDisciplinaCFO
        fields = [
            'id', 'church', 'turma', 'turma_name', 'polo_name', 'curso_name',
            'disciplina', 'disciplina_name', 'disciplina_workload_hours',
            'professor', 'professor_name', 'calculation_method',
            'calculation_method_display', 'passing_grade', 'is_active',
            'assessment_count', 'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'created_at', 'updated_at']

    def get_professor_name(self, obj):
        return _membership_display(obj.professor)

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        turma = attrs.get('turma', getattr(self.instance, 'turma', None))
        disciplina = attrs.get(
            'disciplina', getattr(self.instance, 'disciplina', None)
        )
        professor = attrs.get('professor', getattr(self.instance, 'professor', None))
        if church is not None:
            if turma is not None and turma.church_id != church.id:
                raise serializers.ValidationError({'turma': 'Turma de outra igreja.'})
            if disciplina is not None and disciplina.church_id != church.id:
                raise serializers.ValidationError(
                    {'disciplina': 'Disciplina de outra igreja.'}
                )
            if (
                turma is not None
                and disciplina is not None
                and disciplina.curso_id != turma.curso_id
            ):
                raise serializers.ValidationError(
                    {'disciplina': 'A disciplina não pertence ao curso da turma.'}
                )
            if professor is not None:
                if professor.church_id != church.id:
                    raise serializers.ValidationError(
                        {'professor': 'Professor de outra igreja.'}
                    )
                if not professor.is_active:
                    raise serializers.ValidationError(
                        {'professor': 'Este vínculo do professor está inativo.'}
                    )
                if professor.role != CFOMembership.Role.PROFESSOR_CFO:
                    raise serializers.ValidationError(
                        {'professor': 'Selecione um vínculo de professor do CFO.'}
                    )
                if professor.user_id is None:
                    raise serializers.ValidationError(
                        {'professor': 'O professor precisa ter um usuário vinculado.'}
                    )
        if turma is not None and disciplina is not None:
            existing = TurmaDisciplinaCFO.objects.filter(
                turma=turma, disciplina=disciplina
            )
            if self.instance is not None:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                raise serializers.ValidationError(
                    {'disciplina': 'Esta disciplina já está ofertada nesta turma.'}
                )
        return attrs


class AvaliacaoCFOSerializer(serializers.ModelSerializer):
    turma = serializers.IntegerField(source='turma_disciplina.turma_id', read_only=True)
    turma_name = serializers.CharField(
        source='turma_disciplina.turma.name', read_only=True
    )
    curso_name = serializers.CharField(
        source='turma_disciplina.turma.curso.name', read_only=True
    )
    disciplina = serializers.IntegerField(
        source='turma_disciplina.disciplina_id', read_only=True
    )
    disciplina_name = serializers.CharField(
        source='turma_disciplina.disciplina.name', read_only=True
    )
    professor_name = serializers.SerializerMethodField()
    type_display = serializers.CharField(source='get_type_display', read_only=True)
    grade_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = AvaliacaoCFO
        fields = [
            'id', 'church', 'turma_disciplina', 'turma', 'turma_name',
            'curso_name', 'disciplina', 'disciplina_name', 'professor_name',
            'title', 'type', 'type_display', 'date', 'weight',
            'is_published', 'published_at', 'grade_count', 'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'church', 'is_published', 'published_at', 'created_at', 'updated_at'
        ]

    def get_professor_name(self, obj):
        return _membership_display(obj.turma_disciplina.professor)

    def validate_title(self, value):
        title = (value or '').strip()
        if not title:
            raise serializers.ValidationError('Informe o título da avaliação.')
        return title

    def validate_weight(self, value):
        if value is not None and value <= 0:
            raise serializers.ValidationError('O peso precisa ser maior que zero.')
        return value

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        offering = attrs.get(
            'turma_disciplina',
            getattr(self.instance, 'turma_disciplina', None),
        )
        if offering is not None and church is not None and offering.church_id != church.id:
            raise serializers.ValidationError(
                {'turma_disciplina': 'Oferta de outra igreja.'}
            )
        if self.instance is not None and offering is not None:
            if self.instance.turma_disciplina_id != offering.id:
                if self.instance.notas.exists():
                    raise serializers.ValidationError(
                        {'turma_disciplina': (
                            'Não é possível mover uma avaliação que já possui notas.'
                        )}
                    )
        return attrs


class NotaCFOSerializer(serializers.ModelSerializer):
    enrollment_name = serializers.CharField(
        source='enrollment.full_name', read_only=True
    )

    class Meta:
        model = NotaCFO
        fields = ['id', 'enrollment', 'enrollment_name', 'value', 'updated_at']
        read_only_fields = ['updated_at']


class CFOEnrollmentDocumentSerializer(serializers.ModelSerializer):
    doc_type_display = serializers.CharField(source='get_doc_type_display', read_only=True)

    class Meta:
        model = CFOEnrollmentDocument
        fields = [
            'id', 'doc_type', 'doc_type_display', 'original_name', 'mime_type',
            'size', 'created_at',
        ]


class CFOPublicTurmaSerializer(serializers.ModelSerializer):
    polo_name = serializers.CharField(source='polo.name', read_only=True)
    curso_name = serializers.CharField(source='curso.name', read_only=True)
    schedule_label = serializers.CharField(read_only=True)

    class Meta:
        model = TurmaCFO
        fields = [
            'id', 'name', 'polo_name', 'curso_name', 'schedule_label',
            'start_date', 'end_date',
        ]


class CFOPublicEnrollmentCreateSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(max_length=200, required=True, allow_blank=False)
    phone = serializers.CharField(max_length=25, required=True, allow_blank=False)
    turma = serializers.PrimaryKeyRelatedField(queryset=TurmaCFO.objects.none())
    cpf = serializers.CharField(
        max_length=14,
        required=True,
        allow_blank=False,
        error_messages={'required': 'Informe o CPF.', 'blank': 'Informe o CPF.'},
    )
    email = serializers.EmailField(
        max_length=254,
        required=True,
        allow_blank=False,
        error_messages={
            'required': 'Informe o e-mail.',
            'blank': 'Informe o e-mail.',
            'invalid': 'Informe um e-mail válido.',
        },
    )
    student_church = serializers.ChoiceField(
        choices=CFOEnrollment.StudentChurch.choices,
        required=True,
        allow_blank=False,
        error_messages={
            'required': 'Selecione a igreja do aluno.',
            'blank': 'Selecione a igreja do aluno.',
            'invalid_choice': 'Selecione uma igreja válida.',
        },
    )
    photo = EnrollmentPhotoField(required=False, allow_null=True)

    class Meta:
        model = CFOEnrollment
        fields = [
            'turma', 'full_name', 'photo', 'cpf', 'rg', 'birth_date', 'marital_status',
            'education_level', 'profession', 'phone', 'email', 'student_church',
            'father_name', 'mother_name', 'born_in_city', 'born_in_state', 'cep',
            'street', 'number', 'neighborhood', 'city', 'state', 'conversion_date',
            'baptism_date', 'holy_spirit_baptism', 'previous_cfo',
            'previous_cfo_course', 'church_roles', 'ministry', 'testimony', 'notes',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        church = self.context.get('church')
        if church is not None:
            self.fields['turma'].queryset = TurmaCFO.objects.filter(
                church=church,
                status=TurmaCFO.Status.ABERTA,
            )

    def validate(self, attrs):
        cpf = (attrs.get('cpf') or '').strip()
        if not cpf or not is_valid_cpf(cpf):
            raise serializers.ValidationError({'cpf': 'Informe um CPF válido.'})
        attrs['cpf'] = cpf
        if not (attrs.get('email') or '').strip():
            raise serializers.ValidationError({'email': 'Informe o e-mail.'})
        if not attrs.get('student_church'):
            raise serializers.ValidationError({'student_church': 'Selecione a igreja do aluno.'})
        return attrs


class CFOEnrollmentSerializer(serializers.ModelSerializer):
    turma_name = serializers.CharField(source='turma.name', read_only=True)
    polo_name = serializers.CharField(source='turma.polo.name', read_only=True)
    curso_name = serializers.CharField(source='turma.curso.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    member_name = serializers.CharField(source='member.name', read_only=True, default='')
    has_account = serializers.SerializerMethodField()

    def get_has_account(self, instance):
        return instance.user_id is not None
    total_lessons = serializers.IntegerField(read_only=True)
    present_count = serializers.IntegerField(read_only=True)
    attendance_percent = serializers.FloatField(read_only=True)
    is_eligible_for_certificate = serializers.BooleanField(read_only=True)
    attachments = serializers.SerializerMethodField()
    cpf = serializers.CharField(
        max_length=14,
        required=False,
        allow_blank=False,
        error_messages={'blank': 'Informe o CPF.'},
    )
    email = serializers.EmailField(
        max_length=254,
        required=False,
        allow_blank=False,
        error_messages={'blank': 'Informe o e-mail.', 'invalid': 'Informe um e-mail válido.'},
    )
    student_church = serializers.ChoiceField(
        choices=CFOEnrollment.StudentChurch.choices,
        required=False,
        allow_blank=False,
        error_messages={
            'blank': 'Selecione a igreja do aluno.',
            'invalid_choice': 'Selecione uma igreja válida.',
        },
    )
    student_church_display = serializers.CharField(
        source='get_student_church_display', read_only=True
    )
    photo = EnrollmentPhotoField(required=False, allow_null=True)

    class Meta:
        model = CFOEnrollment
        fields = [
            'id', 'church', 'turma', 'turma_name', 'polo_name', 'curso_name',
            'member', 'member_name', 'has_account', 'status', 'status_display', 'full_name',
            'photo', 'cpf', 'rg', 'birth_date', 'marital_status', 'education_level',
            'profession', 'phone', 'email', 'student_church', 'student_church_display',
            'father_name', 'mother_name',
            'born_in_city', 'born_in_state', 'cep', 'street', 'number',
            'neighborhood', 'city', 'state', 'conversion_date', 'baptism_date',
            'holy_spirit_baptism', 'previous_cfo', 'previous_cfo_course',
            'church_roles', 'ministry', 'testimony', 'documents', 'notes',
            'status_reason', 'enrolled_at', 'approved_at', 'approved_by',
            'total_lessons', 'present_count', 'attendance_percent',
            'is_eligible_for_certificate', 'attachments', 'created_at', 'updated_at',
        ]
        read_only_fields = [
            'church', 'approved_at', 'approved_by', 'created_at', 'updated_at',
        ]

    def get_attachments(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        church = getattr(user, 'church', None)
        if not user or not getattr(user, 'is_authenticated', False) or church is None:
            return []
        if not is_cfo_staff(user, church) and not has_church_cfo_admin(user, church):
            return []
        if obj.church_id != church.id:
            return []
        return CFOEnrollmentDocumentSerializer(
            obj.attachments.all(), many=True
        ).data

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        turma = attrs.get('turma', getattr(self.instance, 'turma', None))
        member = attrs.get('member', getattr(self.instance, 'member', None))
        if turma is not None and church is not None and turma.church_id != church.id:
            raise serializers.ValidationError({'turma': 'Turma de outra igreja.'})
        if member is not None and church is not None and member.church_id != church.id:
            raise serializers.ValidationError({'member': 'Membro de outra igreja.'})
        if not attrs.get('full_name') and member is not None:
            attrs['full_name'] = member.name
        if not attrs.get('full_name') and not getattr(self.instance, 'full_name', ''):
            raise serializers.ValidationError({'full_name': 'Informe o nome do aluno.'})
        cpf = (attrs.get('cpf', getattr(self.instance, 'cpf', '')) or '').strip()
        if not cpf or not is_valid_cpf(cpf):
            raise serializers.ValidationError({'cpf': 'Informe um CPF válido.'})
        attrs['cpf'] = cpf
        email = (attrs.get('email', getattr(self.instance, 'email', '')) or '').strip()
        if not email:
            raise serializers.ValidationError({'email': 'Informe o e-mail.'})
        attrs['email'] = email
        student_church = attrs.get(
            'student_church', getattr(self.instance, 'student_church', '')
        )
        if not student_church:
            raise serializers.ValidationError({'student_church': 'Selecione a igreja do aluno.'})
        return attrs


class CFOAttendanceSerializer(serializers.ModelSerializer):
    enrollment_name = serializers.CharField(source='enrollment.full_name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = CFOAttendance
        fields = [
            'id', 'lesson', 'enrollment', 'enrollment_name', 'status',
            'status_display', 'justification', 'recorded_by', 'created_at',
            'updated_at',
        ]
        read_only_fields = ['recorded_by', 'created_at', 'updated_at']

    def validate(self, attrs):
        lesson = attrs.get('lesson', getattr(self.instance, 'lesson', None))
        enrollment = attrs.get('enrollment', getattr(self.instance, 'enrollment', None))
        if lesson and enrollment and lesson.turma_id != enrollment.turma_id:
            raise serializers.ValidationError(
                'A matrícula não pertence à turma desta aula.'
            )
        return attrs


class CFOLessonSerializer(serializers.ModelSerializer):
    turma_name = serializers.CharField(source='turma.name', read_only=True)
    teacher_name = serializers.SerializerMethodField()
    attendance_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = CFOLesson
        fields = [
            'id', 'church', 'turma', 'turma_name', 'title', 'topic',
            'description', 'date', 'start_time', 'end_time', 'teacher',
            'teacher_name', 'is_cancelled', 'attendance_count',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'created_at', 'updated_at']

    def get_teacher_name(self, obj):
        if obj.teacher_id is None:
            return ''
        teacher = obj.teacher
        if teacher.member_id:
            return teacher.member.name
        return _user_display(teacher.user)

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        turma = attrs.get('turma', getattr(self.instance, 'turma', None))
        if turma is not None and church is not None and turma.church_id != church.id:
            raise serializers.ValidationError({'turma': 'Turma de outra igreja.'})
        teacher = attrs.get('teacher', getattr(self.instance, 'teacher', None))
        if teacher is not None and turma is not None and teacher.church_id != turma.church_id:
            raise serializers.ValidationError({'teacher': 'Professor de outra igreja.'})
        return attrs


class CFOMaterialSerializer(serializers.ModelSerializer):
    file_url = serializers.SerializerMethodField()
    curso_name = serializers.CharField(source='curso.name', read_only=True, default='')
    turma_name = serializers.CharField(source='turma.name', read_only=True, default='')
    lesson_title = serializers.CharField(source='lesson.title', read_only=True, default='')
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = CFOMaterial
        fields = [
            'id', 'church', 'curso', 'curso_name', 'turma', 'turma_name',
            'lesson', 'lesson_title', 'title', 'description', 'file',
            'file_url', 'file_size', 'mime_type', 'is_published',
            'created_by', 'created_by_name', 'created_at', 'updated_at',
        ]
        read_only_fields = [
            'church', 'file_size', 'mime_type', 'created_by', 'created_at',
            'updated_at',
        ]
        extra_kwargs = {'file': {'write_only': True, 'required': False}}

    def get_file_url(self, obj):
        if not obj.file:
            return None
        try:
            return obj.file.url
        except Exception:  # pragma: no cover - storage defensivo
            return None

    def get_created_by_name(self, obj):
        return _user_display(obj.created_by)

    def validate_file(self, value):
        if value is None:
            return value
        size = getattr(value, 'size', 0)
        if size > MAX_MATERIAL_SIZE:
            raise serializers.ValidationError('O arquivo deve ter no máximo 20 MB.')
        name = (getattr(value, 'name', '') or '').lower()
        extension = name[name.rfind('.'):] if '.' in name else ''
        if extension not in ALLOWED_MATERIAL_EXTENSIONS:
            raise serializers.ValidationError('Envie apenas arquivos PDF.')
        content_type = getattr(value, 'content_type', '') or ''
        if content_type and content_type not in ALLOWED_MATERIAL_MIME:
            raise serializers.ValidationError('Envie apenas arquivos PDF.')
        return value

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        turma = attrs.get('turma', getattr(self.instance, 'turma', None))
        curso = attrs.get('curso', getattr(self.instance, 'curso', None))
        if turma is not None and church is not None and turma.church_id != church.id:
            raise serializers.ValidationError({'turma': 'Turma de outra igreja.'})
        if curso is not None and church is not None and curso.church_id != church.id:
            raise serializers.ValidationError({'curso': 'Curso de outra igreja.'})
        return attrs


class CFONoticeSerializer(serializers.ModelSerializer):
    author_name = serializers.SerializerMethodField()
    audience_display = serializers.CharField(source='get_audience_display', read_only=True)
    priority_display = serializers.CharField(source='get_priority_display', read_only=True)
    polo_name = serializers.CharField(source='polo.name', read_only=True, default='')
    turma_name = serializers.CharField(source='turma.name', read_only=True, default='')
    reads_count = serializers.IntegerField(read_only=True, default=0)
    is_read = serializers.SerializerMethodField()
    is_expired = serializers.BooleanField(read_only=True)

    class Meta:
        model = CFONotice
        fields = [
            'id', 'church', 'author', 'author_name', 'title', 'body',
            'audience', 'audience_display', 'priority', 'priority_display',
            'polo', 'polo_name', 'turma', 'turma_name', 'is_pinned',
            'published_at', 'expires_at', 'is_expired', 'reads_count',
            'is_read', 'created_at', 'updated_at',
        ]
        read_only_fields = ['church', 'author', 'created_at', 'updated_at']

    def get_author_name(self, obj):
        return _user_display(obj.author)

    def get_is_read(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        return obj.reads.filter(user=user).exists()

    def validate(self, attrs):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        audience = attrs.get('audience', getattr(self.instance, 'audience', None))
        polo = attrs.get('polo', getattr(self.instance, 'polo', None))
        turma = attrs.get('turma', getattr(self.instance, 'turma', None))
        if polo is not None and church is not None and polo.church_id != church.id:
            raise serializers.ValidationError({'polo': 'Polo de outra igreja.'})
        if turma is not None and church is not None and turma.church_id != church.id:
            raise serializers.ValidationError({'turma': 'Turma de outra igreja.'})
        if audience == CFONotice.Audience.POLO and polo is None:
            raise serializers.ValidationError({'polo': 'Selecione o polo do aviso.'})
        if audience == CFONotice.Audience.TURMA and turma is None:
            raise serializers.ValidationError({'turma': 'Selecione a turma do aviso.'})
        return attrs


class CFONoticeReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = CFONoticeRead
        fields = ['id', 'notice', 'user', 'read_at']
        read_only_fields = ['user', 'read_at']


class CFOCertificateTemplateSerializer(serializers.ModelSerializer):
    background_url = serializers.SerializerMethodField()
    orientation_display = serializers.CharField(
        source='get_orientation_display', read_only=True
    )

    class Meta:
        model = CFOCertificateTemplate
        fields = [
            'id', 'church', 'name', 'orientation', 'orientation_display',
            'background_image', 'background_url', 'fields_layout',
            'default_verse', 'is_active', 'created_at',
        ]
        read_only_fields = ['church', 'created_at']

    def get_background_url(self, obj):
        if not obj.background_image:
            return None
        try:
            return obj.background_image.url
        except Exception:  # pragma: no cover - storage defensivo
            return None


class CFOCertificateSerializer(serializers.ModelSerializer):
    template_name = serializers.CharField(source='template.name', read_only=True, default='')
    enrollment_name = serializers.CharField(source='enrollment.full_name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    validation_url = serializers.SerializerMethodField()

    class Meta:
        model = CFOCertificate
        fields = [
            'id', 'church', 'template', 'template_name', 'enrollment',
            'enrollment_name', 'member', 'student_name', 'cpf', 'course_name',
            'polo_name', 'workload_hours', 'period', 'completion_date',
            'attendance_percent', 'verse', 'director_name', 'validation_code',
            'validation_url', 'status', 'status_display', 'issued_by',
            'issued_at',
        ]
        read_only_fields = [
            'church', 'validation_code', 'issued_by', 'issued_at',
        ]

    def get_validation_url(self, obj):
        return f'/validar-cfo/{obj.validation_code}'


class CFOCertificateIssueSerializer(serializers.Serializer):
    enrollment = serializers.PrimaryKeyRelatedField(
        queryset=CFOEnrollment.objects.all()
    )
    template = serializers.PrimaryKeyRelatedField(
        queryset=CFOCertificateTemplate.objects.all(), required=False, allow_null=True
    )
    director_name = serializers.CharField(required=False, allow_blank=True, default='')
    verse = serializers.CharField(required=False, allow_blank=True, default='')
    completion_date = serializers.DateField(required=False)

    def validate_enrollment(self, value):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        if church is not None and value.church_id != church.id:
            raise serializers.ValidationError('Matrícula de outra igreja.')
        return value

    def validate_template(self, value):
        request = self.context.get('request')
        church = getattr(request.user, 'church', None) if request else None
        if value is not None and church is not None and value.church_id != church.id:
            raise serializers.ValidationError('Modelo de outra igreja.')
        return value


class CFOCertificateBatchIssueSerializer(serializers.Serializer):
    enrollments = serializers.ListField(
        child=serializers.IntegerField(), allow_empty=False
    )
    template = serializers.PrimaryKeyRelatedField(
        queryset=CFOCertificateTemplate.objects.all(), required=False, allow_null=True
    )
    director_name = serializers.CharField(required=False, allow_blank=True, default='')
    completion_date = serializers.DateField(required=False)


class CFOCertificatePublicSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    is_valid = serializers.BooleanField(read_only=True)

    class Meta:
        model = CFOCertificate
        fields = [
            'student_name', 'course_name', 'polo_name', 'workload_hours',
            'period', 'completion_date', 'attendance_percent', 'director_name',
            'validation_code', 'status', 'status_display', 'is_valid',
            'issued_at',
        ]


def build_certificate_from_enrollment(
    enrollment, *, template=None, director_name='', verse='', completion_date=None,
    issued_by=None,
):
    turma = enrollment.turma
    curso = turma.curso
    period_label = ''
    if turma.start_date and turma.end_date:
        period_label = (
            f'{turma.start_date:%m/%Y} – {turma.end_date:%m/%Y}'
        )
    elif turma.start_date:
        period_label = f'{turma.start_date:%m/%Y}'
    return CFOCertificate.objects.create(
        church=enrollment.church,
        template=template,
        enrollment=enrollment,
        member=enrollment.member,
        student_name=enrollment.full_name,
        cpf=enrollment.cpf,
        course_name=curso.name,
        polo_name=turma.polo.name,
        workload_hours=curso.workload_hours,
        period=period_label,
        completion_date=completion_date or timezone.localdate(),
        attendance_percent=enrollment.attendance_percent,
        verse=verse or (template.default_verse if template else ''),
        director_name=director_name,
        issued_by=issued_by,
    )
