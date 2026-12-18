from rest_framework import serializers
from beetlesgallery.beetles_app import scoped_access
from beetlesgallery.beetles_app.areas import BOXES, has_area
from beetlesgallery.beetles_app.models import (
    ImageAsset,
    Beetles,
    featured_species_status_for_image,
    live_featured_asset_id_for_species,
)


class ImageAssetSerializer(serializers.ModelSerializer):
    """
    Serializer for ImageAsset model.
    Returns all image metadata and file URLs.
    """
    class Meta:
        model = ImageAsset
        fields = '__all__'
        read_only_fields = ['added_by', 'upload_batch']   # provenance is read-only, never editable via API

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        if request is not None:
            user = getattr(request, "user", None)
            if has_area(user, BOXES):
                data["can_edit"] = True
            elif self.context.get("scoped_queryset_verified"):
                data["can_edit"] = not instance.is_validated
            else:
                data["can_edit"] = scoped_access.can_edit_image(user, instance)
        if self.context.get("include_featured_species"):
            data["featured_species"] = featured_species_status_for_image(instance.id)
        return data


class SpeciesSerializer(serializers.Serializer):
    """
    Serializer for species from valid_species.csv with associated images.
    Returns all taxonomy fields from CSV plus any beetle specimens that depict this species.
    """
    valid_species_id = serializers.CharField()
    
    # Bridge camelCase API expectations to the new snake_case database model attributes
    scientificName = serializers.CharField(source='scientific_name', allow_blank=True, allow_null=True)
    scientificNameAuthority = serializers.CharField(source='scientific_name_authority', allow_blank=True, allow_null=True)
    
    subfamily = serializers.CharField(allow_blank=True, allow_null=True)
    tribe = serializers.CharField(allow_blank=True, allow_null=True)
    subtribe = serializers.CharField(allow_blank=True, allow_null=True)
    genus = serializers.CharField(allow_blank=True, allow_null=True)
    species = serializers.CharField(allow_blank=True, allow_null=True)
    subspecies = serializers.CharField(allow_blank=True, allow_null=True)
    authority = serializers.CharField(allow_blank=True, allow_null=True)
    
    # Bridge remaining camelCase fields
    authorityYear = serializers.CharField(source='authority_year', allow_blank=True, allow_null=True)
    originalGenus = serializers.CharField(source='original_genus', allow_blank=True, allow_null=True)


class BeetlesSerializer(serializers.ModelSerializer):
    """
    Serializer for Beetles (specimen) model.
    Includes full nested ImageAsset data plus taxonomy information from reference.
    Now also includes bounding box annotation fields.
    """
    # For reading, return full ImageAsset object
    image_asset = ImageAssetSerializer(read_only=True)
    # For writing, accept image_asset UUID
    image_asset_id = serializers.UUIDField(write_only=True, required=False, allow_null=True)

    subfamily = serializers.SerializerMethodField()
    genus = serializers.SerializerMethodField()
    tribe = serializers.SerializerMethodField()
    scientific_name = serializers.SerializerMethodField()

    # Bbox user fields with readable usernames
    bbox_created_by_username = serializers.CharField(source='bbox_created_by.username', read_only=True)
    bbox_validated_by_username = serializers.CharField(source='bbox_validated_by.username', read_only=True)

    # Taxonomy Browser manual representative-photo state for this ROI's depicted species
    is_featured_for_species = serializers.SerializerMethodField()
    other_featured_exists = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = Beetles
        fields = '__all__'

    def get_can_edit(self, obj):
        request = self.context.get("request")
        if request is None:
            return True
        user = getattr(request, "user", None)
        if has_area(user, BOXES):
            return True
        if self.context.get("scoped_queryset_verified"):
            img_validated = bool(obj.image_asset and obj.image_asset.is_validated)
            return not obj.bbox_is_validated and not img_validated
        return scoped_access.can_edit_roi(user, obj)

    def _featured_holder(self, obj):
        sid = (obj.depicts_valid_name_id or '').strip()
        if not sid:
            return None
        preloaded = self.context.get('featured_holders')
        if preloaded is not None:
            return preloaded.get(sid)
        cache_map = getattr(self, '_featured_holder_cache', None)
        if cache_map is None:
            cache_map = self._featured_holder_cache = {}
        if sid not in cache_map:
            cache_map[sid] = live_featured_asset_id_for_species(sid)
        return cache_map[sid]

    def get_is_featured_for_species(self, obj):
        if not obj.image_asset_id:
            return False
        holder = self._featured_holder(obj)
        return holder == obj.image_asset_id

    def get_other_featured_exists(self, obj):
        if not obj.image_asset_id:
            return False
        holder = self._featured_holder(obj)
        return holder is not None and holder != obj.image_asset_id

    def get_subfamily(self, obj):
        """Look up subfamily natively from Postgres Taxon relationship"""
        return obj.taxon.subfamily if obj.taxon else None

    def get_genus(self, obj):
        """Look up genus natively from Postgres Taxon relationship"""
        return obj.taxon.genus if obj.taxon else None

    def get_tribe(self, obj):
        """Look up tribe natively from Postgres Taxon relationship"""
        return obj.taxon.tribe if obj.taxon else None

    def get_scientific_name(self, obj):
        """Look up scientific name natively from Postgres Taxon relationship"""
        return obj.taxon.scientific_name if obj.taxon else None

    def validate(self, data):
        """
        Resolve ImageAsset relations and validate bounding box coordinates.
        Ensures coordinates are within [0, 1] range and box doesn't extend beyond bounds.
        """
        # 1. Resolve image_asset_id to an actual ImageAsset ORM object dynamically
        image_asset_id = data.pop('image_asset_id', None)
        if image_asset_id:
            try:
                data['image_asset'] = ImageAsset.objects.get(id=image_asset_id)
            except ImageAsset.DoesNotExist:
                raise serializers.ValidationError({'image_asset_id': f'ImageAsset with id {image_asset_id} does not exist'})

        # 2. Extract bounding box data
        bbox_x = data.get('bbox_x')
        bbox_y = data.get('bbox_y')
        bbox_width = data.get('bbox_width')
        bbox_height = data.get('bbox_height')

        errors = {}

        # 3. Geometric Validation
        if 'bbox_x' in data and bbox_x is not None:
            if not (0 <= bbox_x <= 1):
                errors['bbox_x'] = f"bbox_x must be between 0 and 1 (got {bbox_x})"
        if 'bbox_y' in data and bbox_y is not None:
            if not (0 <= bbox_y <= 1):
                errors['bbox_y'] = f"bbox_y must be between 0 and 1 (got {bbox_y})"
        if 'bbox_width' in data and bbox_width is not None:
            if not (0 < bbox_width <= 1):
                errors['bbox_width'] = f"bbox_width must be between 0 and 1 (got {bbox_width})"
        if 'bbox_height' in data and bbox_height is not None:
            if not (0 < bbox_height <= 1):
                errors['bbox_height'] = f"bbox_height must be between 0 and 1 (got {bbox_height})"

        if bbox_x is not None and bbox_width is not None and bbox_x + bbox_width > 1.0001:
            errors['bbox_width'] = f"Box extends beyond right edge (bbox_x + bbox_width = {bbox_x + bbox_width})"
        if bbox_y is not None and bbox_height is not None and bbox_y + bbox_height > 1.0001:
            errors['bbox_height'] = f"Box extends beyond bottom edge (bbox_y + bbox_height = {bbox_y + bbox_height})"

        if errors:
            raise serializers.ValidationError(errors)

        return data