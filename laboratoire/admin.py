from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from .models import (
    ParfumPersonnalise, ParfumPersonnaliseLigne,
    EssencePersonnalisee, EssencePersonnaliseeLigne,
    IAConversation, IAConversationMessage, IAConversationSummary,
    CouleurParfum,
)


@admin.register(CouleurParfum)
class CouleurParfumAdmin(admin.ModelAdmin):
    list_display = ('nom', 'code_hex', 'actif')
    list_filter = ('actif',)
    search_fields = ('nom', 'code_hex')


class ParfumPersonnaliseLigneInline(admin.TabularInline):
    model = ParfumPersonnaliseLigne
    extra = 1
    fields = ('essence', 'essence_personnalisee', 'quantite_ml', 'prix_par_ml_snapshot', 'prix_ligne')
    readonly_fields = ('prix_ligne',)
    autocomplete_fields = ('essence',)


@admin.register(ParfumPersonnalise)
class ParfumPersonnaliseAdmin(admin.ModelAdmin):
    list_display = ('id', 'nom', 'client_info', 'prix_total', 'statut', 'date_creation', 'voir_lignes')
    list_filter = ('statut', 'date_creation')
    search_fields = ('nom', 'client__user__email', 'client__user__username', 'client__user__first_name', 'client__user__last_name')
    readonly_fields = ('date_creation', 'date_modification', 'prix_essences', 'prix_total', 'prix_flacon_snapshot')
    inlines = [ParfumPersonnaliseLigneInline]
    
    fieldsets = (
        ('Informations générales', {
            'fields': ('client', 'nom', 'description')
        }),
        ('Composition', {
            'fields': ('flacon',)
        }),
        ('Prix', {
            'fields': ('prix_essences', 'prix_flacon_snapshot', 'prix_total')
        }),
        ('Suivi laboratoire', {
            'fields': ('statut', 'note_laboratoire')
        }),
        ('Dates', {
            'fields': ('date_creation', 'date_modification'),
            'classes': ('collapse',)
        }),
    )
    
    def client_info(self, obj):
        """Affiche les infos du client"""
        return format_html(
            '<b>{}</b><br/><small>{}</small>',
            obj.client.user.get_full_name() or obj.client.user.email,
            obj.client.telephone
        )
    client_info.short_description = 'Client'

    def voir_lignes(self, obj):
        count = obj.lignes.count()
        return format_html(
            '<a href="{}" target="_blank">{} ingrédient(s)</a>',
            f'/admin/laboratoire/essencepersonnaliseligne/?essence_personnalisee__id__exact={obj.id}',
            count
        )
    voir_lignes.short_description = 'Ingrédients'
    
    def voir_lignes(self, obj):
        """Lien pour voir les lignes de composition"""
        count = obj.lignes.count()
        return format_html(
            '<a href="{}" target="_blank">{} essence(s)</a>',
            f"/admin/laboratoire/parfumpersonnaliseligne/?parfum_personnalise__id__exact={obj.id}",
            count
        )
    voir_lignes.short_description = 'Composition'
    
    def get_queryset(self, request):
        return super().get_queryset(request).select_related('client', 'client__user', 'flacon')
    
    actions = ['valider_creations']
    
    def valider_creations(self, request, queryset):
        """Action pour valider plusieurs créations"""
        updated = queryset.update(statut='validé')
        self.message_user(request, f'{updated} création(s) validée(s).')
    valider_creations.short_description = 'Valider les créations sélectionnées'


@admin.register(ParfumPersonnaliseLigne)
class ParfumPersonnaliseLigneAdmin(admin.ModelAdmin):
    list_display = ('id', 'parfum_personnalise', 'essence', 'essence_personnalisee', 'quantite_ml', 'prix_par_ml_snapshot', 'prix_ligne')
    list_filter = ('parfum_personnalise__statut',)
    search_fields = ('parfum_personnalise__nom', 'essence__essence__nom', 'essence_personnalisee__nom')
    readonly_fields = ('prix_ligne',)
    autocomplete_fields = ('parfum_personnalise', 'essence')
    
    fieldsets = (
        ('Lien', {
            'fields': ('parfum_personnalise', 'essence', 'essence_personnalisee')
        }),
        ('Quantité et prix', {
            'fields': ('quantite_ml', 'prix_par_ml_snapshot', 'prix_ligne')
        }),
    )
    
    def get_queryset(self, request):
        return super().get_queryset(request).select_related('parfum_personnalise', 'parfum_personnalise__client', 'essence', 'essence__essence', 'essence_personnalisee')


@admin.register(EssencePersonnaliseeLigne)
class EssencePersonnaliseeLigneAdmin(admin.ModelAdmin):
    list_display = ('id', 'essence_personnalisee', 'ingredient', 'quantite_ml', 'prix_ligne')
    autocomplete_fields = ('essence_personnalisee', 'ingredient')


class EssencePersonnaliseeLigneInline(admin.TabularInline):
    model = EssencePersonnaliseeLigne
    extra = 1
    fields = ('ingredient', 'quantite_ml', 'prix_par_ml_snapshot', 'prix_ligne')
    readonly_fields = ('prix_par_ml_snapshot', 'prix_ligne')
    autocomplete_fields = ('ingredient',)


@admin.register(EssencePersonnalisee)
class EssencePersonnaliseeAdmin(admin.ModelAdmin):
    list_display = ('id', 'nom', 'client_info', 'prix_par_ml_calcule', 'date_creation', 'voir_lignes')
    list_filter = ('date_creation',)
    search_fields = ('nom', 'client__user__email', 'client__user__username')
    readonly_fields = ('prix_par_ml_calcule', 'date_creation')
    inlines = [EssencePersonnaliseeLigneInline]

    fieldsets = (
        ('Informations générales', {
            'fields': ('client', 'nom')
        }),
        ('Prix', {
            'fields': ('prix_par_ml_calcule',)
        }),
        ('Dates', {
            'fields': ('date_creation',),
            'classes': ('collapse',)
        }),
    )

    def client_info(self, obj):
        return format_html(
            '<b>{}</b><br/><small>{}</small>',
            obj.client.user.get_full_name() or obj.client.user.email,
            obj.client.telephone
        )
    client_info.short_description = 'Client'

    def voir_lignes(self, obj):
        count = obj.lignes.count()
        return format_html(
            '<a href="{}" target="_blank">{} ingrédient(s)</a>',
            f'/admin/laboratoire/essencepersonnaliseligne/?essence_personnalisee__id__exact={obj.id}',
            count
        )
    voir_lignes.short_description = 'Ingrédients'


# ============================================================
# DISCUSSIONS IA (Numba AI / LIA) — Consultation & Purge Admin
# ============================================================
class IAConversationSummaryInline(admin.StackedInline):
    model = IAConversationSummary
    extra = 0
    fields = ('summary_text', 'updated_at')
    readonly_fields = ('updated_at',)


class IAConversationMessageInline(admin.TabularInline):
    model = IAConversationMessage
    extra = 0
    fields = ('role', 'content', 'created_at')
    readonly_fields = ('created_at',)
    ordering = ('created_at',)


@admin.register(IAConversation)
class IAConversationAdmin(admin.ModelAdmin):
    list_display = ('id', 'client_info', 'session_key', 'nombre_messages', 'apercu_resume', 'updated_at')
    list_filter = ('created_at', 'updated_at')
    search_fields = ('client__user__email', 'client__user__username', 'client__user__first_name', 'session_key', 'messages__content')
    readonly_fields = ('created_at', 'updated_at')
    inlines = [IAConversationSummaryInline, IAConversationMessageInline]
    actions = ['vider_discussions']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('client', 'client__user', 'summary')

    @admin.display(description='Client')
    def client_info(self, obj):
        if obj.client and obj.client.user:
            return obj.client.user.get_full_name() or obj.client.user.email
        return f"Anonyme ({obj.session_key})"

    @admin.display(description='Messages')
    def nombre_messages(self, obj):
        return obj.messages.count()

    @admin.display(description='Résumé')
    def apercu_resume(self, obj):
        try:
            txt = obj.summary.summary_text or ''
            return f"{txt[:70]}..." if len(txt) > 70 else (txt or '—')
        except IAConversationSummary.DoesNotExist:
            return '—'

    @admin.action(description='Vider les discussions sélectionnées (messages + résumés)')
    def vider_discussions(self, request, queryset):
        conv_ids = list(queryset.values_list('id', flat=True))
        nb_msgs, _ = IAConversationMessage.objects.filter(conversation_id__in=conv_ids).delete()
        nb_sums, _ = IAConversationSummary.objects.filter(conversation_id__in=conv_ids).delete()
        self.message_user(
            request,
            f"{len(conv_ids)} discussion(s) vidée(s) ({nb_msgs} message(s) et {nb_sums} résumé(s) supprimé(s))."
        )


@admin.register(IAConversationMessage)
class IAConversationMessageAdmin(admin.ModelAdmin):
    list_display = ('id', 'conversation', 'role', 'apercu_contenu', 'created_at')
    list_filter = ('role', 'created_at')
    search_fields = ('content', 'conversation__client__user__email', 'conversation__session_key')
    readonly_fields = ('created_at',)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('conversation', 'conversation__client', 'conversation__client__user')

    @admin.display(description='Contenu')
    def apercu_contenu(self, obj):
        return f"{obj.content[:90]}..." if len(obj.content) > 90 else obj.content


@admin.register(IAConversationSummary)
class IAConversationSummaryAdmin(admin.ModelAdmin):
    list_display = ('id', 'conversation', 'apercu_resume', 'updated_at')
    list_filter = ('updated_at',)
    search_fields = ('summary_text', 'conversation__client__user__email', 'conversation__session_key')
    readonly_fields = ('updated_at',)
    actions = ['vider_resumes']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('conversation', 'conversation__client', 'conversation__client__user')

    @admin.display(description='Résumé')
    def apercu_resume(self, obj):
        txt = obj.summary_text or ''
        return f"{txt[:90]}..." if len(txt) > 90 else (txt or '—')

    @admin.action(description='Vider le texte des résumés sélectionnés')
    def vider_resumes(self, request, queryset):
        updated = queryset.update(summary_text='')
        self.message_user(request, f"{updated} résumé(s) vidé(s).")
