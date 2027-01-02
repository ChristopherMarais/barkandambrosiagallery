from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from ..areas import AI_RECOMMEND, ANNOTATE, BOXES, VALIDATE, has_area
from .. import review_order, scoped_access
import uuid
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import FileResponse
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from beetlesgallery.beetles_app.models import (
    ImageAsset,
    Beetles,
    ImageLock,
    live_featured_asset_ids_for_species,
    prune_stale_featured_for_species,
)
from .. import roi_defaults
from .. import label_history as roi_history
from .serializers import ImageAssetSerializer, BeetlesSerializer, SpeciesSerializer
import os
import logging

logger = logging.getLogger(__name__)


class _RollBack(Exception):
    """Raised inside a transaction.atomic() block to undo it without an error to report."""


class IsStaffUser(IsAuthenticated):
    """
    Permission class for the annotation API: allows global box/record curators (areas.BOXES / ANNOTATE) as well as
    active users with scoped access to their own uploaded images or assigned ImageAssets. Scoped users are strictly
    isolated to their accessible queryset and unvalidated objects by each viewset method.
    """
    def has_permission(self, request, view):
        is_authenticated = super().has_permission(request, view)
        return bool(is_authenticated and scoped_access.can_open_annotate(request.user))


# What someone who may only edit boxes can send for an ROI
BOX_FIELDS = {"bbox_x", "bbox_y", "bbox_width", "bbox_height"}
BOX_ONLY_ALLOWED = BOX_FIELDS | {"id", "image_asset", "image_asset_id"}


def require_records(request):
    """Names, metadata, validation and deleting records need "edit names and records" (areas.ANNOTATE)."""
    if not has_area(request.user, ANNOTATE):
        raise PermissionDenied("Your account can edit boxes only.")


def require_validate(request):
    """Marking records validated (or taking it back) needs areas.VALIDATE, whatever else the account may edit."""
    if not has_area(request.user, VALIDATE):
        raise PermissionDenied("Your account cannot validate records.")


def validation_change(data, instance, field):
    """True when ``data`` would change ``instance.field`` (validated or not). Clearing the last box also clears its
    validation: that is part of removing a box, not a validation change."""
    if field not in (data or {}):
        return False
    if field == "bbox_is_validated" and "bbox_x" in data and data.get("bbox_x") is None:
        return False
    wanted = data.get(field)
    if isinstance(wanted, str):
        wanted = wanted.strip().lower() in ("1", "true", "yes", "t")
    return bool(wanted) != bool(getattr(instance, field, False))


def require_box_fields_only(request, data):
    """Someone who may only edit boxes can change nothing but the box (and say which image a new box is on)."""
    if has_area(request.user, ANNOTATE):
        return
    # (removing the last box sends bbox_is_validated false with it: that is part of removing a box)
    extra = sorted(k for k, v in (data or {}).items()
                   if k not in BOX_ONLY_ALLOWED and not (k == "bbox_is_validated" and v is False))
    if extra:
        raise PermissionDenied(f"Your account can edit boxes only (not {', '.join(extra)}).")


class ImageAssetViewSet(viewsets.ModelViewSet):
    """
    API endpoint for ImageAsset records.
    """
    # --> UPDATED: Filter out soft-deleted images
    queryset = ImageAsset.objects.filter(is_deleted=False)
    serializer_class = ImageAssetSerializer
    permission_classes = [IsStaffUser] # Required so only staff can validate/update

    def get_queryset(self):
        return scoped_access.filter_accessible_images(
            ImageAsset.objects.filter(is_deleted=False),
            self.request.user,
        )

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['scoped_queryset_verified'] = True
        if self.action in ('retrieve', 'update', 'partial_update'):
            ctx['include_featured_species'] = True
        return ctx

    # --> NEW: Soft delete attribution
    def perform_destroy(self, instance):
        require_records(self.request)
        instance.delete(deleted_by=self.request.user)

    def perform_update(self, serializer):
        user = self.request.user
        instance = serializer.instance
        if validation_change(serializer.initial_data, instance, "is_validated") or serializer.validated_data.get("is_validated") is True:
            require_validate(self.request)
        if not has_area(user, ANNOTATE):
            if not has_area(user, BOXES):
                if not scoped_access.can_edit_image(user, instance):
                    raise PermissionDenied("This image is validated and locked, or not assigned to you.")
            elif not scoped_access.can_edit_image(user, instance):
                require_records(self.request)
        # Automatically track who updated/validated the image
        serializer.save(last_updated_by=user)

    def perform_create(self, serializer):
        require_records(self.request)
        serializer.save()

    @action(detail=True, methods=['get'])
    def download(self, request, pk=None):
        asset = self.get_object()
        if not asset.image_file:
            return Response({'error': 'No image file available'}, status=404)
        return FileResponse(asset.image_file.open('rb'))

    @action(detail=True, methods=['post'], url_path='classify')
    def classify(self, request, pk=None):
        """
        "Generate AI recommendation": add IBBI-AI's boxes and species to this image as new, unvalidated ROIs, and its
        name as a suggestion on an existing ROI under a found box (see classify_assist.add_rois).
        POST /api/v1/image-assets/{uuid}/classify/  {"architecture": "ibbi_dinov3", "box_threshold": 0.25}
        (the model keys are in beetlesgallery/tools/ibbi_models.py; the names from before ibbi 0.3 still work)
        """
        from beetlesgallery.tools import ibbi_models

        from ..classify_assist import ClassifyError, add_rois, call_classifier, user_message
        if not has_area(request.user, AI_RECOMMEND):
            raise PermissionDenied("Your account cannot generate AI recommendations.")
        asset = self.get_object()
        if not has_area(request.user, BOXES) and not scoped_access.can_edit_image(request.user, asset):
            raise PermissionDenied("This image is validated and locked, or not assigned to you.")
        if not asset.image_file:
            return Response({'error': 'This image has no file.'}, status=400)
        lock = getattr(asset, 'active_lock', None)
        if lock and lock.locked_by != request.user and not lock.is_expired():
            return Response({'error': f'Being edited by {lock.locked_by.username}'}, status=status.HTTP_409_CONFLICT)
        try:
            threshold = min(1.0, max(0.05, float(request.data.get('box_threshold', 0.25))))
        except (TypeError, ValueError):
            threshold = 0.25
        try:
            with asset.image_file.open('rb') as fh:
                data = fh.read()
            result = call_classifier(data, os.path.basename(asset.image_file.name), 'image/jpeg',
                                     request.data.get('architecture') or ibbi_models.DEFAULT, threshold)
            counts = add_rois(asset, result, request.user)
        except ClassifyError as exc:
            # The details go to the server log; the annotator gets a fixed, plain text for what went wrong.
            logger.warning("AI recommendation for image %s failed: %s", asset.pk, exc)
            return Response({'error': user_message(exc)}, status=502)
        return Response({**counts, 'model': result.get('model_used', '')})

    @action(detail=True, methods=['post'], url_path='heartbeat')
    def heartbeat(self, request, pk=None):
        """
        Refresh the lock on this image to prevent concurrent editing.
        Called automatically by the frontend every 60 seconds.
        """
        asset = self.get_object()
        if not scoped_access.can_lock_image(request.user, asset):
            raise PermissionDenied("This image is validated and locked, or not assigned to you.")
        
        if hasattr(asset, 'active_lock') and asset.active_lock:
            lock = asset.active_lock
            if lock.locked_by != request.user and not lock.is_expired():
                return Response(
                    {'error': f'Being edited by {lock.locked_by.username}'}, 
                    status=status.HTTP_409_CONFLICT
                )
            if lock.locked_by == request.user:
                lock.updated_at = timezone.now()
                lock.save(update_fields=['updated_at'])
                return Response({'status': 'Lock refreshed'})
                
        ImageLock.objects.update_or_create(
            image_asset=asset,
            defaults={'locked_by': request.user, 'updated_at': timezone.now()}
        )
        return Response({'status': 'Lock acquired'})

    @action(detail=True, methods=['post'], permission_classes=[IsStaffUser])
    def lock(self, request, pk=None):
        """
        Acquire a lock on this image for the current user.
        Prevents concurrent editing by multiple users.

        POST /api/v1/image-assets/{uuid}/lock/

        Returns:
            - 200: Lock acquired successfully
            - 409: Image already locked by another user (with lock details)
        """
        asset = self.get_object()
        if not scoped_access.can_lock_image(request.user, asset):
            raise PermissionDenied("This image is validated and locked, or not assigned to you.")
        user = request.user

        ImageLock.cleanup_expired_locks()

        try:
            existing_lock = ImageLock.objects.select_related('locked_by').get(image_asset=asset)
            if existing_lock.locked_by == user:
                existing_lock.save()
                return Response({
                    'success': True,
                    'message': 'Lock refreshed',
                    'locked_by': user.username,
                    'locked_at': existing_lock.locked_at
                })

            if existing_lock.is_expired():
                existing_lock.delete()
            else:
                return Response({
                    'success': False,
                    'error': 'Image is currently locked by another user',
                    'locked_by': existing_lock.locked_by.username,
                    'locked_at': existing_lock.locked_at,
                    'locked_for_minutes': ImageLock.LOCK_TIMEOUT_MINUTES
                }, status=409)

        except ImageLock.DoesNotExist:
            pass

        lock = ImageLock.objects.create(
            image_asset=asset,
            locked_by=user
        )

        return Response({
            'success': True,
            'message': 'Lock acquired',
            'locked_by': user.username,
            'locked_at': lock.locked_at
        })

    @action(detail=True, methods=['post'], permission_classes=[IsStaffUser])
    def unlock(self, request, pk=None):
        """
        Release the lock on this image for the current user.

        POST /api/v1/image-assets/{uuid}/unlock/

        Returns:
            - 200: Lock released successfully
            - 404: No lock exists or not locked by current user
        """
        asset = self.get_object()
        if not scoped_access.can_lock_image(request.user, asset):
            raise PermissionDenied("This image is validated and locked, or not assigned to you.")
        user = request.user

        try:
            lock = ImageLock.objects.get(image_asset=asset, locked_by=user)
            lock.delete()
            return Response({
                'success': True,
                'message': 'Lock released'
            })
        except ImageLock.DoesNotExist:
            return Response({
                'success': False,
                'message': 'No active lock found for this user'
            }, status=404)

    @action(detail=True, methods=['post'], permission_classes=[IsStaffUser], url_path='unvalidate')
    def unvalidate(self, request, pk=None):
        """
        Staff endpoint to unvalidate an image and all its ROIs.
        POST /api/v1/image-assets/{uuid}/unvalidate/
        """
        require_validate(request)
        asset = self.get_object()
        asset.unvalidate(user=request.user)
        return Response({
            'success': True,
            'is_validated': False,
            'message': 'Image and all associated ROIs have been marked as unvalidated.'
        })

    @action(detail=True, methods=['post'], permission_classes=[IsStaffUser], url_path='validate')
    def validate(self, request, pk=None):
        """
        Staff endpoint to validate an image and all its ROIs.
        POST /api/v1/image-assets/{uuid}/validate/
        """
        require_validate(request)
        asset = self.get_object()
        is_validated = asset.validate(user=request.user)
        return Response({
            'success': True,
            'is_validated': is_validated,
            'message': ('Image and all associated ROIs have been marked as validated.' if is_validated
                        else 'Image has no bounding boxes, so it cannot be validated.')
        })


class BeetlesViewSet(viewsets.ModelViewSet):
    serializer_class = BeetlesSerializer
    permission_classes = [IsStaffUser]

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['scoped_queryset_verified'] = True
        holders = getattr(self, '_featured_holders', None)
        if holders is not None:
            ctx['featured_holders'] = holders
        return ctx

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        items = list(page) if page is not None else list(queryset)
        self._featured_holders = live_featured_asset_ids_for_species(
            obj.depicts_valid_name_id for obj in items if obj.depicts_valid_name_id
        )
        try:
            serializer = self.get_serializer(items, many=True)
            if page is not None:
                return self.get_paginated_response(serializer.data)
            return Response(serializer.data)
        finally:
            self._featured_holders = None

    def get_queryset(self):
        queryset = scoped_access.filter_accessible_beetles(
            Beetles.objects.select_related(
                'image_asset',
                'taxon',
                'bbox_created_by',
                'bbox_validated_by',
            ).filter(is_deleted=False),
            self.request.user,
        )

        subfamily = self.request.query_params.get('subfamily')
        if subfamily:
            queryset = queryset.filter(taxon__subfamily__iexact=subfamily)

        image_asset_id = self.request.query_params.get('image_asset')
        if image_asset_id:
            # As they were drawn. Without an order the box that was changed last came last, and "box 1" was another one each time.
            queryset = queryset.filter(image_asset_id=image_asset_id).order_by(F('bbox_created_at').asc(nulls_first=True), 'id')

        has_bbox = self.request.query_params.get('has_bbox')
        if has_bbox == 'true':
            queryset = queryset.exclude(bbox_x__isnull=True)
        elif has_bbox == 'false':
            queryset = queryset.filter(bbox_x__isnull=True)

        return queryset

    def perform_destroy(self, instance):
        user = self.request.user
        if not has_area(user, BOXES):
            if not scoped_access.can_edit_roi(user, instance):
                raise PermissionDenied("This ROI or image is validated and locked, or not assigned to you.")
        elif not has_area(user, ANNOTATE) and not scoped_access.can_edit_roi(user, instance):
            # Someone who edits boxes only may remove a box that is nothing more: no name, not validated.
            if instance.depicts_valid_name_id or instance.bbox_is_validated:
                raise PermissionDenied("Your account can edit boxes only: this ROI has a name or is validated.")
        instance.delete(deleted_by=user)

    def perform_create(self, serializer):
        """
        Create a new bbox annotation or update an existing template beetle.
        Delegates all database writes strictly to serializer.save().
        """
        user = self.request.user
        target_asset = serializer.validated_data.get('image_asset')
        if serializer.validated_data.get("bbox_is_validated") is True:
            require_validate(self.request)
        if not has_area(user, BOXES):
            if target_asset is None or not scoped_access.can_edit_image(user, target_asset):
                raise PermissionDenied("You cannot create ROIs on this image (it is validated and locked, or not assigned to you).")
        elif not has_area(user, ANNOTATE):
            if not (target_asset is not None and scoped_access.can_edit_image(user, target_asset)):
                require_box_fields_only(self.request, serializer.initial_data)
        # Base audit fields for any creation or update
        save_kwargs = {
            'last_updated_by': user
        }

        # Determine if the payload contains bounding box geometry
        if serializer.validated_data.get('bbox_x') is not None:
            save_kwargs.update({
                'bbox_created_by': user,
                'bbox_created_at': timezone.now()
            })

            # Extract the resolved ImageAsset object injected by BeetlesSerializer.validate()
            image_asset = target_asset

            if image_asset:
                # 1. A "Template/Ghost" ROI (has metadata, but NULL bbox coordinates) is filled in;
                #    serializer.instance makes serializer.save() an UPDATE instead of an INSERT.
                # 2. Otherwise the new ROI copies the metadata of the most recent existing ROI.
                #    (The same rules give the classifier's boxes their metadata, see roi_defaults.py.)
                template_beetle = roi_defaults.template_roi(image_asset)
                if template_beetle:
                    if not has_area(user, ANNOTATE) and template_beetle.bbox_is_validated:
                        raise PermissionDenied("This ROI is validated and locked.")
                    serializer.instance = template_beetle
                else:
                    save_kwargs.update(roi_defaults.inherited_fields(roi_defaults.latest_roi(image_asset)))

        # 3. Terminal Execution: Execute the save exclusively through the serializer pipeline
        serializer.save(**save_kwargs)

    def perform_update(self, serializer):
        user = self.request.user
        instance = serializer.instance
        if not has_area(user, ANNOTATE):
            if "image_asset" in serializer.validated_data:
                new_asset = serializer.validated_data.get("image_asset")
                if new_asset is None or new_asset.pk != instance.image_asset_id:
                    raise PermissionDenied("You cannot move an ROI to a different image.")
            raw_data = serializer.initial_data if isinstance(serializer.initial_data, dict) else {}
            for asset_key in ("image_asset", "image_asset_id"):
                if asset_key in raw_data:
                    raw_val = raw_data.get(asset_key)
                    if raw_val is None or str(raw_val).strip() != str(instance.image_asset_id or ""):
                        raise PermissionDenied("You cannot move an ROI to a different image.")
        if not has_area(user, BOXES):
            if not scoped_access.can_edit_roi(user, instance):
                raise PermissionDenied("This ROI or image is validated and locked, or not assigned to you.")
            if validation_change(serializer.initial_data, instance, "bbox_is_validated") or serializer.validated_data.get("bbox_is_validated") is True:
                require_validate(self.request)
        else:
            if not has_area(user, ANNOTATE) and not scoped_access.can_edit_roi(user, instance):
                require_box_fields_only(self.request, serializer.initial_data)
            if validation_change(serializer.initial_data, instance, "bbox_is_validated"):
                require_validate(self.request)
        old_species_id = (serializer.instance.depicts_valid_name_id or "").strip()
        old_image_id = serializer.instance.image_asset_id
        old_beetle_id = serializer.instance.id
        serializer.instance._name_by_hand = True   # a curator's name always shows (identification.py)
        # 3. If frontend sends a PATCH setting bbox to null (Last ROI Deletion)
        if 'bbox_x' in serializer.validated_data and serializer.validated_data.get('bbox_x') is None:
            # We DO NOT delete the record. We keep the Ghost ROI alive.
            serializer.save(
                bbox_created_by=None,
                bbox_created_at=None,
                bbox_validated_by=None,
                bbox_validated_at=None,
                bbox_is_validated=False,
                last_updated_by=self.request.user
            )
            return

        if serializer.validated_data.get('bbox_is_validated') is True:
            updated = serializer.save(
                bbox_validated_by=self.request.user,
                bbox_validated_at=timezone.now(),
                last_updated_by=self.request.user
            )
        elif serializer.validated_data.get('bbox_is_validated') is False:
            updated = serializer.save(
                bbox_validated_by=None,
                bbox_validated_at=None,
                bbox_is_validated=False,
                last_updated_by=self.request.user
            )
        else:
            updated = serializer.save(last_updated_by=self.request.user)

        new_species_id = (updated.depicts_valid_name_id or "").strip()
        if old_species_id and old_species_id != new_species_id and old_image_id:
            prune_stale_featured_for_species(old_image_id, old_species_id, deleted_beetle_id=old_beetle_id)

    @action(detail=True, methods=['post'], permission_classes=[IsStaffUser], url_path='unvalidate')
    def unvalidate(self, request, pk=None):
        """
        Staff endpoint to unvalidate a specific ROI.
        POST /api/v1/beetles/{uuid}/unvalidate/
        """
        require_validate(request)
        beetle = self.get_object()
        beetle.unvalidate(user=request.user)
        return Response({
            'success': True,
            'bbox_is_validated': False,
            'image_is_validated': beetle.image_asset.is_validated if beetle.image_asset else False,
            'message': 'ROI unvalidated successfully.'
        })

    @action(detail=True, methods=['post'], permission_classes=[IsStaffUser], url_path='validate')
    def validate(self, request, pk=None):
        """
        Staff endpoint to validate a specific ROI.
        POST /api/v1/beetles/{uuid}/validate/
        """
        require_validate(request)
        beetle = self.get_object()
        beetle.validate(user=request.user)
        return Response({
            'success': True,
            'bbox_is_validated': True,
            'image_is_validated': beetle.image_asset.is_validated if beetle.image_asset else False,
            'message': 'ROI validated successfully.'
        })

    @action(detail=True, methods=['post'], permission_classes=[IsStaffUser], url_path='accept-ai-suggestion')
    def accept_ai_suggestion(self, request, pk=None):
        """
        "Use <species>" under the AI suggestion on the annotation page: the ROI takes the species an IBBI-AI prediction
        ranks first. A curator naming it makes it their Expert ID (identification.py), shown over any earlier name like
        every hand edit; it is not validated. Returns the ROI.
        POST /api/v1/beetles/{uuid}/accept-ai-suggestion/  {"valid_species_id": "1733"}
        """
        from beetlesgallery.beetles_app.models import ModelPrediction, Taxon
        beetle = self.get_object()
        is_global_annotator = has_area(request.user, ANNOTATE)
        if not is_global_annotator and not scoped_access.can_edit_roi(request.user, beetle):
            raise PermissionDenied("Your account cannot edit names on this ROI.")
        lock = ImageLock.objects.filter(image_asset_id=beetle.image_asset_id).select_related('locked_by').first()
        if lock and lock.locked_by_id != request.user.id and not lock.is_expired():
            return Response({'error': f'{lock.locked_by.username} is editing this image.'},
                            status=status.HTTP_409_CONFLICT)
        data = request.data if isinstance(request.data, dict) else {}
        species = str(data.get('valid_species_id') or '').strip()
        # newest model first, as the page lists them
        prediction = ModelPrediction.objects.filter(roi=beetle, valid_species_id=species).first() if species else None
        if prediction is None:
            return Response({'error': 'IBBI-AI does not suggest that species for this ROI.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if not Taxon.objects.filter(valid_species_id=species).exists():
            return Response({'error': 'That species is not in the species list.'}, status=status.HTTP_400_BAD_REQUEST)
        old_species_id = (beetle.depicts_valid_name_id or '').strip()
        beetle.depicts_valid_name_id = species
        beetle.label_source = Beetles.LabelSource.EXPERT if is_global_annotator else Beetles.LabelSource.COMMUNITY
        beetle.label_source_detail = f'IBBI-AI suggestion accepted by {request.user.username}'[:255]
        beetle.last_updated_by = request.user
        beetle._name_by_hand = True   # a curator's choice always shows (identification.py)
        beetle._change_reason = f'Accepted the IBBI-AI suggestion ({prediction.model_name})'[:100]
        beetle.save()
        if old_species_id and old_species_id != species and beetle.image_asset_id:
            prune_stale_featured_for_species(beetle.image_asset_id, old_species_id, deleted_beetle_id=beetle.id)
        return Response(self.get_serializer(beetle).data)

    @action(detail=False, methods=['patch'], url_path='bulk-update')
    def bulk_update(self, request):
        """
        Accepts a JSON array of dicts: [{"id": "uuid", "bbox_x": 0.5, ...}, ...]
        Updates all records in a single atomic database transaction.
        """
        data = request.data
        if not isinstance(data, list):
            return Response({"error": "Expected a list of objects."}, status=status.HTTP_400_BAD_REQUEST)

        # 1. Extract IDs and map existing instances from the database
        is_global_boxer = has_area(request.user, BOXES)
        if not is_global_boxer:
            requested_ids = []
            seen_ids = set()
            for item in data:
                if not isinstance(item, dict) or not item.get('id'):
                    return Response({"error": "Each item must be an object with an id."}, status=status.HTTP_400_BAD_REQUEST)
                try:
                    parsed_id = uuid.UUID(str(item.get('id')).strip())
                except (ValueError, TypeError, AttributeError):
                    return Response({"error": "Invalid ROI id in batch."}, status=status.HTTP_400_BAD_REQUEST)
                if parsed_id not in seen_ids:
                    seen_ids.add(parsed_id)
                    requested_ids.append(parsed_id)
            instances = list(
                Beetles.objects.filter(id__in=requested_ids, is_deleted=False).select_related(
                    'image_asset', 'taxon', 'bbox_created_by', 'bbox_validated_by'
                )
            )
            instance_map = {str(inst.id): inst for inst in instances}
            if len(instance_map) != len(requested_ids):
                return Response(
                    {"error": "One or more ROIs are unavailable or not assigned to you. Nothing was saved."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            for item in data:
                inst = instance_map.get(str(uuid.UUID(str(item.get('id')).strip())))
                if inst is None or not scoped_access.can_edit_roi(request.user, inst):
                    return Response(
                        {"error": "One or more ROIs are validated and locked, or not assigned to you. Nothing was saved."},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                if validation_change(item, inst, "bbox_is_validated") or item.get("bbox_is_validated") is True:
                    return Response(
                        {"error": "Your account cannot validate records. Nothing was saved."},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                for asset_key in ("image_asset", "image_asset_id"):
                    if asset_key in item:
                        raw_val = item.get(asset_key)
                        if raw_val is None or str(raw_val).strip() != str(inst.image_asset_id or ""):
                            return Response(
                                {"error": "You cannot move an ROI to a different image. Nothing was saved."},
                                status=status.HTTP_403_FORBIDDEN,
                            )
        else:
            ids = [item.get('id') for item in data if isinstance(item, dict) and item.get('id')]
            instances = Beetles.objects.filter(id__in=ids, is_deleted=False).select_related(
                'image_asset', 'taxon', 'bbox_created_by', 'bbox_validated_by'
            )
            instance_map = {str(inst.id): inst for inst in instances}

        saved_instances = []
        invalid = None
        try:
            # 2. Open a single database transaction
            with transaction.atomic():
                for item in data:
                    raw_id = item.get('id') if isinstance(item, dict) else None
                    if not is_global_boxer and raw_id is not None:
                        key_id = str(uuid.UUID(str(raw_id).strip()))
                    else:
                        key_id = str(raw_id).strip().lower() if raw_id is not None else ''
                    inst = instance_map.get(key_id)
                    if inst:
                        # 3. Initialize serializer with partial=True for sparse updates
                        serializer = self.get_serializer(inst, data=item, partial=True)
                        if not serializer.is_valid():
                            # Field-level messages from the serializer are meant for the user.
                            invalid = {"id": str(inst.id), "errors": serializer.errors}
                            raise _RollBack()

                        # 4. Route through perform_update to trigger your existing Validation/Ghost ROI logic!
                        self.perform_update(serializer)
                        saved_instances.append(serializer.instance)

            self._featured_holders = live_featured_asset_ids_for_species(
                obj.depicts_valid_name_id for obj in saved_instances if obj.depicts_valid_name_id
            )
            try:
                results = self.get_serializer(saved_instances, many=True).data
            finally:
                self._featured_holders = None

            return Response(results, status=status.HTTP_200_OK)
        except _RollBack:
            # One row failed validation: the whole batch is rolled back.
            return Response(
                {"error": "Invalid data; nothing was saved.", "details": invalid},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except PermissionDenied as exc:
            return Response({"error": f"{exc.detail} Nothing was saved."}, status=status.HTTP_403_FORBIDDEN)
        except Exception:
            # Anything else is a server-side problem: log it, don't echo it to the client.
            logger.exception("Bulk update failed in BeetlesViewSet.bulk_update")
            return Response(
                {"error": "Bulk update failed; nothing was saved."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(detail=False, methods=['get'], url_path='images-with-annotations')
    def images_with_annotations(self, request):
        """
        Unified API Feed for the Annotation Tool.
        """
        from django.db.models import Count, Q, Exists, OuterRef, Prefetch
        from django.core.paginator import Paginator
        from beetlesgallery.beetles_app.utils import build_query_q, filter_beetles_queryset, FILTERS_CONFIG

        page_num = int(request.GET.get('page', 1))
        page_size = min(int(request.GET.get('page_size', 50)), 200)
        ordering = request.GET.get('ordering', 'newest')
        search = request.GET.get('search', '').strip()

        beetles_qs = scoped_access.filter_accessible_beetles(
            Beetles.objects.filter(is_deleted=False),
            request.user,
        )

        if search:
            q_obj, _ = build_query_q(search)
            q_obj |= Q(image_asset__image_file__icontains=search) | Q(image_asset__id__icontains=search)
            beetles_qs = beetles_qs.filter(q_obj)

        active_filters = {}
        for cfg in FILTERS_CONFIG:
            vals = request.GET.getlist(cfg["param"])
            clean_vals = [v.strip() for v in vals if v.strip()]
            if clean_vals:
                active_filters[cfg["param"]] = clean_vals

        if active_filters:
            beetles_qs = filter_beetles_queryset(beetles_qs, active_filters, None, None, None, None)

        # Enforce is_deleted=False and scoped visibility across the board
        valid_image_ids = beetles_qs.filter(is_deleted=False).values('image_asset_id')

        # "Why review it" and the game's filters narrow the images; the boxes are counted on those (further down).
        # Narrowed without the list's own search and filters: the boxes are asked those already, and once is quicker.
        every_image = scoped_access.filter_accessible_images(ImageAsset.objects.filter(is_deleted=False), request.user)
        narrowed = every_image

        # Game label proposals waiting for a curator (game_queue): only build the full database-wide
        # queue when filtering or sorting by it; otherwise read the cache or scope to the current page.
        from django.core.cache import cache
        from beetlesgallery.beetles_app import game_queue
        game_filter = request.GET.get('game', '')
        queue = None
        if game_filter in ('any', 'expert') or ordering == 'game_confidence':
            queue = game_queue.by_image()
        if game_filter in ('any', 'expert'):
            narrowed = narrowed.filter(id__in=game_queue.ranked_ids(queue, expert_only=game_filter == 'expert'))
        elif game_filter == 'reported':
            # photos people flagged (in the game or on a details page), waiting for a curator (they are out of the game
            # until then). The automatic label check's reports are not theirs: those are "disputed" below.
            from beetlesgallery.beetles_app.game_label_check import LABEL_CHECK_USER
            from beetlesgallery.beetles_app.models import GameReport
            narrowed = narrowed.filter(id__in=GameReport.objects.filter(status=GameReport.Status.OPEN)
                                       .exclude(reporter__username=LABEL_CHECK_USER).values('roi__image_asset_id'))
        elif game_filter == 'applied':
            # labels the game wrote into the database (curator-accepted or automatic), to check or revert (#427)
            from beetlesgallery.beetles_app.game_applied import applied_rois
            narrowed = narrowed.filter(id__in=applied_rois().values('image_asset_id'))
        elif game_filter == 'disputed':
            # validated labels most reliable players dispute (game_label_check): likely mislabelled
            from beetlesgallery.beetles_app.game_label_check import LABEL_CHECK_USER
            from beetlesgallery.beetles_app.models import GameReport
            narrowed = narrowed.filter(id__in=GameReport.objects.filter(
                status=GameReport.Status.OPEN, reporter__username=LABEL_CHECK_USER).values('roi__image_asset_id'))

        # "Most useful first" (review_order): why an image is worth reviewing, and the order further down
        why = request.GET.get('why', '')
        narrowed = review_order.because(narrowed, why)
        base_image_qs = narrowed.filter(id__in=valid_image_ids)

        # PERFORMANCE: Only compute aggregate stats on initial page load (page 1), directly on base_image_qs
        # (without wrapping the heavy GROUP BY + Exists annotated queryset).
        stats_data = None
        if page_num == 1:
            img_stats = base_image_qs.aggregate(
                val_count=Count('id', filter=Q(is_validated=True)),
                unval_count=Count('id', filter=Q(is_validated=False)),
            )
            # a question of its own: as a part of the one above, Postgres looked up the boxes of every image one by one
            with_bbox = base_image_qs.filter(Exists(
                Beetles.objects.filter(image_asset_id=OuterRef('pk'), bbox_x__isnull=False, is_deleted=False)
            )).count()
            boxes = beetles_qs.filter(bbox_x__isnull=False, is_deleted=False)
            if narrowed is not every_image:   # otherwise the question stays as it was
                boxes = boxes.filter(image_asset_id__in=narrowed.values('id'))
            roi_stats = boxes.aggregate(
                val_count=Count('id', filter=Q(bbox_is_validated=True)),
                unval_count=Count('id', filter=Q(bbox_is_validated=False))
            )
            stats_data = {
                'images_validated': img_stats['val_count'] or 0,
                'images_unvalidated': img_stats['unval_count'] or 0,
                'images_no_bbox': img_stats['val_count'] + img_stats['unval_count'] - with_bbox,
                'rois_validated': roi_stats['val_count'] or 0,
                'rois_unvalidated': roi_stats['unval_count'] or 0
            }

        unvalidated_rois = Beetles.objects.filter(
            image_asset_id=OuterRef('pk'),
            bbox_x__isnull=False,
            bbox_is_validated=False,
            is_deleted=False
        )

        image_qs = base_image_qs.select_related('active_lock__locked_by').prefetch_related(
            Prefetch('specimens', queryset=Beetles.objects.filter(is_deleted=False)
                     .select_related('taxon')
                     .only('id', 'image_asset_id', 'taxon_id', 'depicts_valid_name_id',
                           'taxon__scientific_name', 'taxon__valid_species_id'))
        ).annotate(
            roi_count=Count('specimens', filter=Q(specimens__bbox_x__isnull=False, specimens__is_deleted=False), distinct=True),
            has_unvalidated_boxes=Exists(unvalidated_rois)
        )

        # Only known sorts are accepted (the value used to go straight into order_by). Empty values go last.
        from django.db.models import F
        sorts = {
            'newest': (F('created_at').desc(nulls_last=True), F('id').desc()),   # so 'oldest' is it turned round
            'oldest': (F('created_at').asc(nulls_last=True),),
            'date_taken': (F('image_date_taken').desc(nulls_last=True),),
            'largest': (F('image_size_bytes').desc(nulls_last=True),),
            'resolution': (F('image_width').desc(nulls_last=True),),
            'name': (F('full_path_at_import').asc(),),
            'unvalidated_first': (F('is_validated').asc(), F('created_at').desc(nulls_last=True)),
            review_order.SORT: review_order.most_useful_first(),
        }
        in_order = base_image_qs.order_by(*sorts.get(ordering, sorts['newest']), 'id').only('id')

        if ordering == 'game_confidence':
            # whatever the filter shows: the most confident proposal first, then the images without one, newest first
            paginator = Paginator(game_queue.RankedFirst(in_order, game_queue.ranked_ids(queue)), page_size)
        else:
            paginator = Paginator(in_order, page_size)
            if stats_data is not None:
                paginator.count = stats_data['images_validated'] + stats_data['images_unvalidated']
            else:
                paginator.count = base_image_qs.count()
        page_obj = paginator.get_page(page_num)
        total_count = paginator.count
        # PERFORMANCE: which images are on the page is known first. Only then are their beetles read and counted
        # (image_qs), instead of those of every image in the database.
        page_ids = [img.pk for img in page_obj.object_list]
        found = image_qs.in_bulk(page_ids)
        page_images = [found[pk] for pk in page_ids if pk in found]

        # Throttle lock-cleanup DELETE so high-frequency GET requests don't write on every page fetch.
        if cache.add("image_locks:cleanup_throttle", 1, 60):
            ImageLock.cleanup_expired_locks()

        if queue is None:
            queue = cache.get(game_queue.CACHE_KEY)
        if queue is None:
            queue = self._page_game_proposals(page_images)

        reasons = (review_order.explain([img.id for img in page_images])
                   if ordering == review_order.SORT or why in review_order.WHY_KEYS else {})

        is_global_boxer = has_area(request.user, BOXES)
        images = []
        for img in page_images:
            lock_info = None
            if hasattr(img, 'active_lock') and img.active_lock:
                lock = img.active_lock
                if not lock.is_expired():
                    lock_info = {
                        'locked_by': lock.locked_by.username,
                        'locked_at': lock.locked_at.isoformat()
                    }

            specimens = list(img.specimens.all())
            first_specimen = specimens[0] if specimens else None
            # One representative name for the whole image (it may hold several beetles): the first specimen that
            # has been named, so the annotation tool's canvas title and image list show a name, not just an ID.
            named_specimen = next((s for s in specimens if s.taxon_id), None)
            species_name = named_specimen.taxon.scientific_name if named_specimen and named_specimen.taxon else None

            images.append({
                'image_asset_id': str(img.id),
                'beetle_id': str(first_specimen.id) if first_specimen else None,
                'filename': os.path.basename(img.image_file.name) if img.image_file else 'unknown',
                'thumbnail_url': img.thumb_small.url if img.thumb_small else None,
                'full_image_url': img.display_url,
                'annotation_count': img.roi_count,
                'has_unvalidated_boxes': img.has_unvalidated_boxes,
                'is_validated': img.is_validated,
                'can_edit': True if is_global_boxer else (not img.is_validated),
                'species_name': species_name,
                'created_at': img.created_at.isoformat() if img.created_at else None,
                'lock': lock_info,
                'game': game_queue.public(queue[str(img.id)]) if str(img.id) in queue else None,
                'why': reasons.get(img.id, ''),
            })

        base_url = request.build_absolute_uri(request.path)
        next_url = None
        prev_url = None
        
        query_string = request.GET.copy()
        if 'page' in query_string: query_string.pop('page')

        if page_obj.has_next():
            query_string['page'] = page_obj.next_page_number()
            next_url = f"{base_url}?{query_string.urlencode()}"

        if page_obj.has_previous():
            query_string['page'] = page_obj.previous_page_number()
            prev_url = f"{base_url}?{query_string.urlencode()}"

        return Response({
            'count': total_count,
            'next': next_url,
            'previous': prev_url,
            'results': images,
            'stats': stats_data  # Will be a dictionary on Page 1, and null on subsequent pages
        })

    @staticmethod
    def _page_game_proposals(page_images):
        """Compute game-proposal badges only for the unvalidated ROIs on the current page."""
        from beetlesgallery.beetles_app import game, game_levels, game_queue
        from beetlesgallery.beetles_app.models import GameAnswer, LabelReview

        roi_ids = [
            s.id for img in page_images
            if not img.is_validated
            for s in img.specimens.all()
        ]
        if not roi_ids:
            return {}
        if not GameAnswer.objects.filter(
            roi_id__in=roi_ids, is_check=False, skipped=False
        ).exclude(mode__in=["odd", "select"]).exists():
            return {}
        entries = game.consensus(roi_ids=roi_ids, voters=game_levels.suggestion_voters())
        if not entries:
            return {}
        reviewed = {}
        for review in LabelReview.objects.filter(roi_id__in=[e["roi"].id for e in entries]).order_by("-reviewed_at"):
            reviewed.setdefault(review.roi_id, review)
        per_image = {}
        for entry in entries:
            roi = entry["roi"]
            if roi.is_deleted or roi.bbox_is_validated:
                continue
            review = reviewed.get(roi.id)
            if review is not None and entry["answers"] <= review.answers:
                continue
            conf = game_queue._confidence(entry)
            image_id = str(roi.image_asset_id)
            if image_id not in per_image or conf["key"] > per_image[image_id]["key"]:
                per_image[image_id] = conf
        return per_image

    @action(detail=True, methods=['get'], url_path='label-history')
    def label_history(self, request, pk=None):
        """
        What this ROI has been called over time and by whom, newest first (#504; label_history.py).
        GET /api/v1/beetles/{uuid}/label-history/ -> {"events": [...], "total": n}  (at most roi_history.LIMIT)
        """
        beetle = self.get_object()
        events, total = roi_history.events_for([beetle.id])[beetle.id]
        return Response({'events': [roi_history.as_json(e) for e in events], 'total': total})

    @action(detail=False, methods=['get'], url_path='label-history-counts')
    def label_history_counts(self, request):
        """
        How many history entries each ROI on an image has, for the closed "Label history (N)" sections.
        GET /api/v1/beetles/label-history-counts/?image_asset={uuid} -> {"counts": {roi_id: n}}
        """
        if not request.query_params.get('image_asset'):
            return Response({'error': 'image_asset is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            ids = list(self.get_queryset().values_list('id', flat=True))
        except (ValueError, DjangoValidationError):
            return Response({'error': 'image_asset is not a valid id.'}, status=status.HTTP_400_BAD_REQUEST)
        counts = roi_history.events_for(ids)
        return Response({'counts': {str(rid): total for rid, (_, total) in counts.items()}})


class SpeciesViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint for species from the native Postgres Taxon table.
    Upgraded to ReadOnlyModelViewSet to support native DRF SearchFilter.
    """
    serializer_class = SpeciesSerializer
    filter_backends = [filters.SearchFilter]
    
    # Define the fields the frontend can search against
    search_fields = ['scientific_name', 'genus', 'species', 'subfamily', 'tribe']

    def get_queryset(self):
        from beetlesgallery.beetles_app.models import Taxon
        qs = Taxon.objects.all()

        # Retain custom exact-match parameters
        subfamily = self.request.query_params.get('subfamily')
        genus = self.request.query_params.get('genus')
        tribe = self.request.query_params.get('tribe')
        species_param = self.request.query_params.get('species')

        if subfamily:
            qs = qs.filter(subfamily__iexact=subfamily)
        if genus:
            qs = qs.filter(genus__iexact=genus)
        if tribe:
            qs = qs.filter(tribe__iexact=tribe)
        if species_param:
            qs = qs.filter(species__iexact=species_param)

        return qs
