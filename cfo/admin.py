from django.contrib import admin

from .models import (
    CFOAttendance,
    CFOCertificate,
    CFOCertificateTemplate,
    CFOEnrollment,
    CFOEnrollmentDocument,
    CFOEnrollmentLink,
    CFOLesson,
    CFOMaterial,
    CFOMembership,
    CFONotice,
    CFONoticeRead,
    CursoCFO,
    PoloCFO,
    TurmaCFO,
)


@admin.register(PoloCFO)
class PoloCFOAdmin(admin.ModelAdmin):
    list_display = ('name', 'church', 'city', 'state', 'is_active')
    list_filter = ('is_active', 'state')
    search_fields = ('name', 'city')


@admin.register(CursoCFO)
class CursoCFOAdmin(admin.ModelAdmin):
    list_display = ('name', 'church', 'level', 'duration_months', 'is_active')
    list_filter = ('level', 'is_active')
    search_fields = ('name',)


@admin.register(TurmaCFO)
class TurmaCFOAdmin(admin.ModelAdmin):
    list_display = ('name', 'church', 'polo', 'curso', 'status', 'start_date')
    list_filter = ('status', 'polo', 'curso')
    search_fields = ('name',)


@admin.register(CFOMembership)
class CFOMembershipAdmin(admin.ModelAdmin):
    list_display = ('id', 'church', 'user', 'member', 'role', 'is_active')
    list_filter = ('role', 'is_active')
    search_fields = ('user__name', 'user__email', 'member__name')


@admin.register(CFOEnrollment)
class CFOEnrollmentAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'church', 'turma', 'status', 'enrolled_at')
    list_filter = ('status', 'turma')
    search_fields = ('full_name', 'cpf', 'phone')


@admin.register(CFOEnrollmentLink)
class CFOEnrollmentLinkAdmin(admin.ModelAdmin):
    list_display = ('church', 'token', 'created_at')
    search_fields = ('church__name', 'token')
    readonly_fields = ('token', 'created_at', 'updated_at')


@admin.register(CFOEnrollmentDocument)
class CFOEnrollmentDocumentAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'doc_type', 'original_name', 'size', 'created_at')
    list_filter = ('doc_type',)
    search_fields = ('enrollment__full_name', 'original_name')


@admin.register(CFOLesson)
class CFOLessonAdmin(admin.ModelAdmin):
    list_display = ('title', 'turma', 'date', 'start_time', 'is_cancelled')
    list_filter = ('is_cancelled', 'turma')
    search_fields = ('title', 'topic')


@admin.register(CFOAttendance)
class CFOAttendanceAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'lesson', 'status')
    list_filter = ('status',)


@admin.register(CFOMaterial)
class CFOMaterialAdmin(admin.ModelAdmin):
    list_display = ('title', 'church', 'curso', 'turma', 'is_published', 'created_at')
    list_filter = ('is_published',)
    search_fields = ('title',)


@admin.register(CFONotice)
class CFONoticeAdmin(admin.ModelAdmin):
    list_display = ('title', 'church', 'audience', 'priority', 'is_pinned', 'published_at')
    list_filter = ('audience', 'priority', 'is_pinned')
    search_fields = ('title', 'body')


@admin.register(CFONoticeRead)
class CFONoticeReadAdmin(admin.ModelAdmin):
    list_display = ('notice', 'user', 'read_at')


@admin.register(CFOCertificateTemplate)
class CFOCertificateTemplateAdmin(admin.ModelAdmin):
    list_display = ('name', 'church', 'orientation', 'is_active')
    list_filter = ('orientation', 'is_active')
    search_fields = ('name',)


@admin.register(CFOCertificate)
class CFOCertificateAdmin(admin.ModelAdmin):
    list_display = ('student_name', 'course_name', 'church', 'status', 'issued_at')
    list_filter = ('status',)
    search_fields = ('student_name', 'validation_code', 'cpf')
