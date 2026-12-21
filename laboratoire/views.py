from decimal import Decimal
import json

from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone
from rest_framework import viewsets, status
from rest_framework.decorators import action, api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from utilisateur.throttles import IARecommandationThrottle
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend
from backend.search import AccentInsensitiveSearchFilter as SearchFilter
from rest_framework.filters import OrderingFilter

from .models import ParfumPersonnalise, EssencePersonnalisee, IAConversation, IAConversationMessage, IAConversationSummary, CouleurParfum
from .serializers import (
    ParfumPersonnaliseSerializer,
    EssencePersonnaliseeSerializer,
    ParfumLabSerializer,
    EssenceLabSerializer,
    AccessoireLabSerializer,
    CouleurParfumSerializer,
)
from .permissions import IsCreatorOrReadOnly
from catalogue.pagination import StandardPagination
from catalogue.models import Parfum, Essence, Accessoire, Flacon, Ingredient
from .utils_ia import demander_recommandation_ia, generer_resume_conversation
from utilisateur.permissions import IsSuperadminOrActiveServeuse


class CouleurParfumViewSet(viewsets.ModelViewSet):
    """Catalogue des couleurs personnalisables. Lecture publique, gestion admin/serveuse."""
    serializer_class = CouleurParfumSerializer
    queryset = CouleurParfum.objects.all()
    pagination_class = None

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [AllowAny()]
        return [IsAuthenticated(), IsSuperadminOrActiveServeuse()]

    def get_queryset(self):
        queryset = CouleurParfum.objects.all()
        if self.action in ['list', 'retrieve'] and not (self.request.user.is_authenticated and (self.request.user.is_staff or self.request.user.is_superuser or getattr(getattr(getattr(self.request.user, 'client', None), 'serveuse', None), 'actif', False))):
            queryset = queryset.filter(actif=True)
        return queryset



class ParfumPersonnaliseViewSet(viewsets.ModelViewSet):
    serializer_class = ParfumPersonnaliseSerializer
    permission_classes = [IsAuthenticated, IsCreatorOrReadOnly]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = [
        'statut',
        'flacon',
        'client__user__email',
        'nom',
        'date_creation',
        'date_modification',
        'prix_total',
    ]
    search_fields = [
        'nom',
        'description',
        'client__user__email',
        'lignes__essence__essence__nom',
        'lignes__essence_personnalisee__nom',
    ]
    ordering_fields = ['prix_total', 'date_creation', 'nom']
    ordering = ['-date_creation']

    def get_permissions(self):
        """Toutes les actions nécessitent une authentification."""
        return [IsAuthenticated(), IsCreatorOrReadOnly()]

    def get_queryset(self):
        queryset = ParfumPersonnalise.objects.all().select_related(
            'flacon', 'client', 'client__user'
        ).prefetch_related(
            'lignes__essence__essence',
            'lignes__essence_personnalisee',
            'lignes__essence_personnalisee__lignes',
            'lignes__essence_personnalisee__lignes__ingredient',
        ).distinct()

        from utilisateur.permissions import is_privileged_dashboard_user

        if is_privileged_dashboard_user(self.request):
            return queryset

        if hasattr(self.request.user, 'client'):
            if self.action in ['update', 'partial_update', 'destroy']:
                return queryset.filter(client=self.request.user.client)
            return queryset.filter(client=self.request.user.client, enregistre=True)

        return queryset.none()

    @action(detail=True, methods=['post'], url_path='recalculer')
    def recalculer(self, request, pk=None):
        parfum = self.get_object()
        parfum.recalculer_prix()
        serializer = self.get_serializer(parfum)
        return Response(serializer.data)


class EssencePersonnaliseeViewSet(viewsets.ModelViewSet):
    serializer_class = EssencePersonnaliseeSerializer
    permission_classes = [IsAuthenticated, IsCreatorOrReadOnly]
    pagination_class = StandardPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = [
        'nom',
        'client__user__email',
        'date_creation',
        'prix_par_ml_calcule',
    ]
    search_fields = ['nom', 'client__user__email', 'lignes__ingredient__nom']
    ordering_fields = ['prix_par_ml_calcule', 'date_creation', 'nom']
    ordering = ['-date_creation']

    def get_permissions(self):
        """Toutes les actions nécessitent une authentification."""
        return [IsAuthenticated(), IsCreatorOrReadOnly()]

    def get_queryset(self):
        queryset = EssencePersonnalisee.objects.all().select_related(
            'client', 'client__user'
        ).prefetch_related('lignes__ingredient').distinct()

        from utilisateur.permissions import is_privileged_dashboard_user

        if is_privileged_dashboard_user(self.request):
            return queryset

        if hasattr(self.request.user, 'client'):
            return queryset.filter(client=self.request.user.client)

        return queryset.none()


def get_ia_conversation(request):
    if not hasattr(request, 'session'):
        raise RuntimeError('Session middleware is requis pour l’historique IA.')

    if not request.session.session_key:
        request.session.create()

    session_key = request.session.get('lia_conversation_key') or request.session.session_key
    client = None
    if getattr(request.user, 'is_authenticated', False) and hasattr(request.user, 'client'):
        client = request.user.client

    conversation = IAConversation.objects.filter(session_key=session_key).first()
    if conversation and client and conversation.client_id not in (None, client.id):
        # Une clé de session ne doit jamais exposer l'historique d'un autre compte.
        conversation = None
    if conversation is None:
        import uuid
        s_key = session_key
        if IAConversation.objects.filter(session_key=s_key).exists():
            s_key = f"client-{client.id if client else 'anon'}-{uuid.uuid4().hex[:16]}"
        conversation = IAConversation.objects.create(session_key=s_key, client=client)
        request.session['lia_conversation_key'] = s_key
    elif client and conversation.client_id is None:
        conversation.client = client
        conversation.save(update_fields=['client'])

    return conversation


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([IARecommandationThrottle])
def ia_recommandation(request):
    """
    Reçoit un prompt de l'utilisateur, interroge l'IA et renvoie des produits.
    Utilise le résumé de conversation en DB pour le contexte (plus efficace que l'historique complet).
    Génère et sauvegarde un nouveau résumé après chaque échange.
    """
    prompt = request.data.get('prompt')
    print(f"\n>>> [VIEW ia_recommandation] Requete POST recue avec prompt: '{prompt}'", flush=True)
    if not prompt:
        return Response({"error": "Veuillez fournir un 'prompt'."}, status=status.HTTP_400_BAD_REQUEST)

    conversation = get_ia_conversation(request)
    user_msg = IAConversationMessage.objects.create(conversation=conversation, role='user', content=prompt)
    conversation.updated_at = timezone.now()
    conversation.save(update_fields=['updated_at'])

    # --- Récupération du résumé et des infos client ---
    if getattr(request.user, 'is_authenticated', False):
        from utilisateur.models import Client
        client, _ = Client.objects.get_or_create(user=request.user)
        prenom = (request.user.first_name or '').strip()
        nom = (request.user.last_name or '').strip()
        nom_complet = f"{prenom} {nom}".strip() or request.user.username
        client_info = {
            'nom': nom_complet,
            'prenom': prenom,
            'nom_famille': nom,
            'email': request.user.email,
        }
    else:
        client = None
        client_info = None

    # Récupérer le résumé existant de la conversation courante
    try:
        summary_obj = conversation.summary
        resume_existant = summary_obj.summary_text or ''
    except IAConversationSummary.DoesNotExist:
        summary_obj = None
        resume_existant = ''

    # Toujours fournir les derniers échanges précédents pour le contexte immédiat
    # (indispensable pour les confirmations courtes comme "vas y voir", "oui" et la persistance du budget).
    history_qs = (
        conversation.messages
        .exclude(id=user_msg.id)
        .order_by('-created_at', '-id')[:10]
        .values('id', 'role', 'content', 'metadata')
    )
    history = list(reversed(list(history_qs)))
    conversation_state = conversation.state if isinstance(conversation.state, dict) else {}
    if (
        conversation_state.get('pending_question')
        and not any(message.get('role') == 'assistant' for message in history)
    ):
        pending_from_state = conversation_state['pending_question']
        history.append({
            'id': conversation_state.get('last_message_id'),
            'role': 'assistant',
            'content': pending_from_state.get('question', ''),
            'metadata': {'_lia_pending_question': pending_from_state},
        })
    from laboratoire.lia_local_model import _is_clear_topic_switch
    is_topic_switch = _is_clear_topic_switch(prompt, history)
    pending_assistant = next(
        (message for message in reversed(history) if message.get('role') == 'assistant'),
        None,
    )
    pending_question = (
        ((pending_assistant or {}).get('metadata') or {}).get('_lia_pending_question')
        if isinstance((pending_assistant or {}).get('metadata'), dict)
        else None
    ) or conversation_state.get('pending_question')
    if (
        (pending_assistant or pending_question)
        and (
            '?' in str((pending_question or {}).get('question') or '')
            or '?' in str((pending_assistant or {}).get('content') or '')
        )
        and not is_topic_switch
    ):
        # Relie la réponse courte (ex. « la deuxième », « oui », un budget) à
        # la dernière question de l'assistant pour garder ce contexte en base.
        user_msg.metadata = {
            **(user_msg.metadata if isinstance(user_msg.metadata, dict) else {}),
            '_lia_answer_to_question': {
                'message_id': (pending_assistant or {}).get('id') or conversation_state.get('last_message_id'),
                'question': (pending_question or {}).get('question') or (pending_assistant or {}).get('content'),
                'type': (pending_question or {}).get('type', 'conversation_followup'),
            },
        }
        user_msg.save(update_fields=['metadata'])
    saved_proposals = []
    from laboratoire.lia_local_model import (
        _conversation_fact_recall_kind,
        _detect_proposal_recall,
        _explicitly_rejected_product_categories,
        _is_composition_rationale_question,
        _is_olfactory_compatibility_question,
        _is_unrequested_proposal_correction,
        _references_previous_perfume,
        _is_proposal_feedback,
    )
    if (
        _conversation_fact_recall_kind(prompt)
        or _is_proposal_feedback(prompt, history=history)
        or _is_composition_rationale_question(prompt)
        or _references_previous_perfume(prompt)
        or _is_unrequested_proposal_correction(prompt)
        or _explicitly_rejected_product_categories(prompt)
        or _detect_proposal_recall(prompt)
        or _is_olfactory_compatibility_question(prompt, history)
    ):
        for message in conversation.messages.filter(role='assistant').order_by('created_at', 'id'):
            metadata = message.metadata if isinstance(message.metadata, dict) else {}
            saved_proposal = metadata.get('_lia_saved_proposal')
            if not saved_proposal:
                has_proposal = (
                    (metadata.get('flacon_id') and metadata.get('essences_pre_faites'))
                    or metadata.get('ingredients_sur_mesure')
                    or metadata.get('parfums_existants_recommandes')
                    or metadata.get('accessoires')
                    or metadata.get('diffuseurs')
                )
                if has_proposal:
                    saved_proposal = {
                        key: metadata.get(key)
                        for key in (
                            'flacon_id',
                            'quantite_demandee_ml',
                            'budget_max_fcfa',
                            'essences_pre_faites',
                            'ingredients_sur_mesure',
                            'parfums_existants_recommandes',
                            'accessoires',
                            'diffuseurs',
                        )
                    }
                    saved_proposal['snapshot'] = {}
                    metadata['_lia_saved_proposal'] = saved_proposal
                    message.metadata = metadata
                    message.save(update_fields=['metadata'])
            if saved_proposal:
                saved_proposals.append({
                    'role': 'assistant',
                    'content': message.content,
                    'metadata': metadata,
                })

    print(f"[VIEW ia_recommandation] Résumé existant: {bool(resume_existant)} ({len(resume_existant)} chars)", flush=True)

    # --- Appel IA ---
    reponse_ia = demander_recommandation_ia(
        prompt,
        history=history,
        client_info=client_info,
        resume=resume_existant or None,
        saved_proposals=saved_proposals,
        conversation_state=conversation_state,
    )
    if "error" in reponse_ia:
        return Response(reponse_ia, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    # --- Sauvegarde du message assistant + JSON complet ---
    assistant_message = reponse_ia.get('message', 'Voici quelques recommandations :')
    # On garde tout le JSON LIA dans metadata (sauf le champ 'message' déjà dans content)
    assistant_metadata = {k: v for k, v in reponse_ia.items() if k != 'message'}
    if '?' in str(assistant_message) and '_lia_pending_question' not in assistant_metadata:
        assistant_metadata['_lia_pending_question'] = {
            'type': 'conversation_followup',
            'question': assistant_message,
        }
    assistant_record = IAConversationMessage.objects.create(
        conversation=conversation,
        role='assistant',
        content=assistant_message,
        metadata=assistant_metadata,
    )

    # État métier compact et explicite : la question en attente et la dernière
    # proposition ne dépendent plus uniquement du texte généré par le modèle.
    next_state = {
        'pending_question': assistant_metadata.get('_lia_pending_question'),
        'last_message_id': assistant_record.id,
        'last_intent': assistant_metadata.get('intent'),
        'last_proposal_message_id': assistant_record.id if assistant_metadata.get('_lia_saved_proposal') else None,
        'rejected_categories': assistant_metadata.get('_lia_pending_question', {}).get('rejected_categories', [])
        if isinstance(assistant_metadata.get('_lia_pending_question'), dict) else [],
    }
    from django.db import transaction
    with transaction.atomic():
        locked_conversation = IAConversation.objects.select_for_update().get(pk=conversation.pk)
        latest_user_message_id = locked_conversation.messages.filter(role='user').order_by('-created_at', '-id').values_list('id', flat=True).first()
        # Une réponse lente à une ancienne requête ne remplace pas l'état d'un tour commencé après.
        if latest_user_message_id == user_msg.id:
            locked_conversation.state = next_state
            locked_conversation.save(update_fields=['state', 'updated_at'])

    # --- Mise à jour du résumé EN ARRIÈRE-PLAN (thread daemon) ---
    # Le client reçoit sa réponse immédiatement.
    # Le résumé est généré et sauvegardé après coup, sans bloquer.
    import threading

    def _mettre_a_jour_resume():
        try:
            from django.db import connection as _conn
            messages_pour_resume = list(
                conversation.messages.order_by('-created_at', '-id')[:10].values('role', 'content')
            )
            messages_pour_resume.reverse()
            nouveau_resume = generer_resume_conversation(messages_pour_resume, resume_existant=resume_existant)
            from django.db import transaction
            with transaction.atomic():
                locked_conversation = IAConversation.objects.select_for_update().get(pk=conversation.pk)
                latest_message_id = locked_conversation.messages.order_by('-created_at', '-id').values_list('id', flat=True).first()
                # Un résumé lent d'un ancien tour ne doit pas remplacer celui d'un tour plus récent.
                if latest_message_id == assistant_record.id:
                    summary, _ = IAConversationSummary.objects.select_for_update().get_or_create(
                        conversation=locked_conversation,
                        defaults={'summary_text': ''},
                    )
                    summary.summary_text = nouveau_resume
                    summary.save(update_fields=['summary_text', 'updated_at'])
            print(f"[RESUME THREAD] Résumé mis à jour en BD pour conv #{conversation.id}.", flush=True)
        except Exception as e:
            print(f"[RESUME THREAD] Erreur (non bloquant): {e}", flush=True)
        finally:
            # Fermer la connexion DB proprement dans le thread secondaire
            from django.db import connections
            connections.close_all()

    t = threading.Thread(target=_mettre_a_jour_resume, daemon=True)
    t.start()

    # --- Nettoyage : ne garder que les 30 derniers messages ---
    ordinary_messages = [
        message['id']
        for message in conversation.messages.order_by('created_at', 'id').values('id', 'metadata')
        if not (
            isinstance(message['metadata'], dict)
            and message['metadata'].get('_lia_saved_proposal')
        )
    ]
    if len(ordinary_messages) > 30:
        ids_a_supprimer = ordinary_messages[:len(ordinary_messages) - 30]
        IAConversationMessage.objects.filter(id__in=ids_a_supprimer).delete()

    # --- Construction de la réponse ---
    ids_parfums = reponse_ia.get('parfums_existants_recommandes', [])
    ids_parfums = [p.get('id') if isinstance(p, dict) else p for p in ids_parfums if p is not None]
    essences_data = reponse_ia.get('essences_pre_faites', [])
    ingredients_data = reponse_ia.get('ingredients_sur_mesure', [])
    ids_accessoires = reponse_ia.get('accessoires', [])
    ids_accessoires = [a.get('id') if isinstance(a, dict) else a for a in ids_accessoires if a is not None]
    ids_diffuseurs = reponse_ia.get('diffuseurs', [])
    ids_diffuseurs = [d.get('id') if isinstance(d, dict) else d for d in ids_diffuseurs if d is not None]
    flacon_id = reponse_ia.get('flacon_id')
    quantite_demandee_ml = reponse_ia.get('quantite_demandee_ml', 0)

    parfums = Parfum.objects.filter(id__in=ids_parfums, actif=True, stock_quantite__gt=0)
    accessoires = Accessoire.objects.filter(id__in=ids_accessoires, actif=True, stock_quantite__gt=0)
    from catalogue.models import DiffuseurParfum as DiffuseurModel
    diffuseurs = DiffuseurModel.objects.filter(id__in=ids_diffuseurs, actif=True, stock_quantite__gt=0)
    flacon = None
    essences_recommandees = []
    ingredients_recommandes = []

    if flacon_id:
        try:
            flacon = Flacon.objects.get(id=flacon_id, actif=True)
        except Flacon.DoesNotExist:
            flacon = None

    essence_ids = [e.get('id') for e in essences_data if isinstance(e, dict)]
    if essence_ids:
        from catalogue.models import LotEssence, Essence
        from catalogue.serializers import EssencePublicSerializer
        for e_data in essences_data:
            if not isinstance(e_data, dict):
                continue
            essence_id = e_data.get('id')
            quantite_ml = float(e_data.get('quantite_ml', 0) or 0)
            if not essence_id:
                continue

            essence_obj = Essence.objects.filter(id=essence_id, actif=True).first()
            if not essence_obj:
                continue

            lot = LotEssence.objects.filter(
                essence=essence_obj, actif=True
            ).order_by('date_reception').first()

            from decimal import Decimal as D
            essence_public_data = EssencePublicSerializer(essence_obj, context={'request': request}).data

            item_dict = {
                'id': essence_obj.id,
                'lot_essence_id': lot.id if lot else None,
                'nom': essence_obj.nom,
                'marque': essence_obj.marque,
                'categorie': essence_obj.categorie,
                'code_reference': essence_obj.code_reference,
                'prix_par_ml': str(essence_obj.prix_par_ml),
                'stock_total_ml': essence_obj.stock_total_ml(),
                'produits_finis': essence_public_data.get('produits_finis', []),
            }

            if flacon and quantite_ml > 0:
                item_dict['quantite_ml'] = quantite_ml
                item_dict['prix_total_quantite'] = str(essence_obj.prix_par_ml * D(str(quantite_ml)))

            essences_recommandees.append(item_dict)

    if ingredients_data and flacon:
        for i_data in ingredients_data:
            if not isinstance(i_data, dict):
                continue
            ingredient_id = i_data.get('id')
            quantite_ml = float(i_data.get('quantite_ml', 0) or 0)
            if not ingredient_id or quantite_ml <= 0:
                continue
            try:
                ingredient = Ingredient.objects.get(id=ingredient_id, actif=True)
                from decimal import Decimal as D
                ingredients_recommandes.append({
                    'id': ingredient.id,
                    'nom': ingredient.nom,
                    'prix_par_ml': str(ingredient.prix_par_ml),
                    'quantite_ml': quantite_ml,
                    'prix_total_quantite': str(ingredient.prix_par_ml * D(str(quantite_ml))),
                })
            except Ingredient.DoesNotExist:
                continue

    afficher_flacon = bool(essences_recommandees or ingredients_recommandes)

    from .serializers import DiffuseurLabSerializer
    response_data = {
        'message': assistant_message,
        'quantite_demandee_ml': quantite_demandee_ml,
        'flacon': {
            'id': flacon.id,
            'nom': flacon.nom,
            'contenance_ml': flacon.contenance_ml,
            'prix_unitaire': str(flacon.prix_unitaire),
        } if flacon and afficher_flacon else None,
        'parfums_existants': ParfumLabSerializer(parfums, many=True).data,
        'essences_pre_faites': essences_recommandees,
        'ingredients_sur_mesure': ingredients_recommandes,
        'accessoires': AccessoireLabSerializer(accessoires, many=True).data,
        'diffuseurs': DiffuseurLabSerializer(diffuseurs, many=True).data,
    }

    if (
        response_data['flacon']
        or response_data['essences_pre_faites']
        or response_data['ingredients_sur_mesure']
        or response_data['parfums_existants']
        or response_data['accessoires']
        or response_data['diffuseurs']
    ):
        assistant_metadata['_lia_request_prompt'] = prompt
        assistant_metadata['_lia_saved_proposal'] = {
            'flacon_id': flacon.id if flacon and afficher_flacon else 0,
            'quantite_demandee_ml': quantite_demandee_ml,
            'budget_max_fcfa': reponse_ia.get('budget_max_fcfa', 0),
            'essences_pre_faites': reponse_ia.get('essences_pre_faites', []),
            'ingredients_sur_mesure': reponse_ia.get('ingredients_sur_mesure', []),
            'parfums_existants_recommandes': ids_parfums,
            'accessoires': ids_accessoires,
            'diffuseurs': ids_diffuseurs,
            'snapshot': response_data,
        }
        assistant_record.metadata = json.loads(
            json.dumps(assistant_metadata, cls=DjangoJSONEncoder)
        )
        assistant_record.save(update_fields=['metadata'])

    # La proposition rendue (avec les produits réellement validés en base)
    # n'est complète qu'après le formatage de response_data ci-dessus.
    next_state['last_proposal_message_id'] = (
        assistant_record.id if assistant_metadata.get('_lia_saved_proposal') else None
    )
    with transaction.atomic():
        locked_conversation = IAConversation.objects.select_for_update().get(pk=conversation.pk)
        latest_user_message_id = locked_conversation.messages.filter(role='user').order_by('-created_at', '-id').values_list('id', flat=True).first()
        if latest_user_message_id == user_msg.id:
            locked_conversation.state = next_state
            locked_conversation.save(update_fields=['state', 'updated_at'])

    print(f"<<< [VIEW ia_recommandation] Succes! Reponse finale envoyee: '{assistant_message[:120]}...'\n", flush=True)
    return Response(response_data)


def _clear_user_ia_discussion(user):
    """
    Vide complètement la discussion IA (messages + résumés + conversations)
    de l'utilisateur connecté uniquement.
    """
    from utilisateur.models import Client

    client, _ = Client.objects.get_or_create(user=user)
    conversations_qs = IAConversation.objects.filter(client=client)
    messages_count = IAConversationMessage.objects.filter(conversation__client=client).count()
    conversations_count = conversations_qs.count()

    IAConversationSummary.objects.filter(conversation__client=client).delete()
    IAConversationMessage.objects.filter(conversation__client=client).delete()
    conversations_qs.delete()

    return {
        'messages_supprimes': messages_count,
        'conversations_supprimees': conversations_count,
    }


@api_view(['GET', 'DELETE'])
@permission_classes([AllowAny])
@throttle_classes([IARecommandationThrottle])
def ia_conversations(request):
    """
    GET : Retourne l'historique de chat sous forme de liste plate de messages.
      - Utilisateur connecté : tous ses messages, toutes conversations confondues.
      - Utilisateur anonyme : messages de la session en cours uniquement.
    DELETE : Vide uniquement la discussion de l'utilisateur connecté.
    """
    if request.method == 'DELETE':
        if not getattr(request.user, 'is_authenticated', False):
            return Response(
                {'detail': 'Authentification requise pour vider votre discussion.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        stats = _clear_user_ia_discussion(request.user)
        return Response({
            'detail': 'Discussion vidée avec succès.',
            **stats,
        })

    if getattr(request.user, 'is_authenticated', False):
        from utilisateur.models import Client
        client, _ = Client.objects.get_or_create(user=request.user)
        session_key = request.session.get('lia_conversation_key') or request.session.session_key
        messages_qs = IAConversationMessage.objects.filter(
            conversation__client=client,
            conversation__session_key=session_key,
        ).order_by('created_at').values('id', 'role', 'content', 'metadata', 'created_at')
        client_label = request.user.first_name or request.user.username
    else:
        # Utilisateur anonyme : messages de la session en cours uniquement
        session_key = request.session.get('lia_conversation_key') or request.session.session_key
        if not session_key:
            return Response({'client': 'Anonyme', 'total_messages': 0, 'messages': []})
        try:
            conversation = IAConversation.objects.get(session_key=session_key)
            messages_qs = conversation.messages.order_by('created_at').values('id', 'role', 'content', 'metadata', 'created_at')
        except IAConversation.DoesNotExist:
            return Response({'client': 'Anonyme', 'total_messages': 0, 'messages': []})
        client_label = 'Anonyme'

    messages_list = [
        {
            'id': m['id'],
            'role': m['role'],
            'content': m['content'],
            'metadata': m['metadata'],
            'created_at': m['created_at'].isoformat(),
        }
        for m in messages_qs
    ]

    return Response({
        'client': client_label,
        'total_messages': len(messages_list),
        'messages': messages_list,
    })


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
@throttle_classes([IARecommandationThrottle])
def vider_resume(request):
    """
    Vide complètement la discussion IA (messages + résumé) de l'utilisateur connecté.
    Seul un utilisateur authentifié peut vider sa propre discussion.
    """
    stats = _clear_user_ia_discussion(request.user)
    return Response({
        'detail': 'Discussion et résumé vidés avec succès.',
        **stats,
    })
