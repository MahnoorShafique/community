import json
import logging

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.fields import (
    ChoiceField,
    Field,
    IntegerField,
    ListField,
    SerializerMethodField,
    empty,
)
from rest_framework.serializers import FileField, ModelSerializer

from taleemabad_core.apps.community.enums import ProfileType
from taleemabad_core.apps.community.models import (
    Comment,
    CommunityNotification,
    Like,
    Poll,
    PollOption,
    Post,
)
from taleemabad_core.apps.community.s3_upload import CommunityMediaUploader
from taleemabad_core.apps.community.tasks import (
    create_mentions_and_notifications_async,
    update_mentions_and_notifications_async,
)
from taleemabad_core.apps.community.utils import get_user_profile_by_type_and_id
from taleemabad_core.apps.schools.models import School
from taleemabad_core.apps.users.models import (
    AreaEducationOfficerProfile,
    CoachProfile,
    PrincipalProfile,
    ProfileParticipant,
    TeacherProfile,
    UserRole,
)

User = get_user_model()
logger = logging.getLogger(__name__)


class MentionsField(Field):
    """
    Custom field to handle mentions from form data.
    Accepts single UUID string, comma-separated UUIDs, or list of UUIDs.
    """

    def to_internal_value(self, data):
        """Convert mentions input to list of UUIDs"""
        import uuid

        if not data:
            return []

        def extract_uuids(text):
            """Extract and validate UUIDs from comma-separated string"""
            uuids = []
            for uuid_str in text.split(","):
                uuid_str = uuid_str.strip()
                if uuid_str:
                    try:
                        uuid.UUID(uuid_str)
                        uuids.append(uuid_str)
                    except ValueError:
                        raise ValidationError(f"Invalid UUID format: {uuid_str}")
            return uuids

        if isinstance(data, str):
            return extract_uuids(data)

        elif isinstance(data, list):
            uuids = []
            for item in data:
                if isinstance(item, str) and item.strip():
                    uuids.extend(extract_uuids(item))
            return uuids

        else:
            raise ValidationError("Mentions must be a string or list of UUIDs")

    def to_representation(self, value):
        return value or []


class MediaToKeepField(Field):
    """
    Custom field to handle existing media items to keep.
    Automatically required during updates, optional during creation.
    """

    REQUIRED_FIELDS = {"url", "type", "filename", "size", "mime_type"}
    VALID_TYPES = {"image", "video"}

    def __init__(self, **kwargs):
        kwargs.setdefault("allow_null", True)
        kwargs.setdefault(
            "help_text", "List of existing media objects to keep (required for updates)"
        )
        super().__init__(**kwargs)

    def get_attribute(self, instance):
        """Called during serialization - not needed for write-only field"""
        return None

    def get_value(self, dictionary):
        """Override to handle missing field based on operation type"""
        # Check if this is an update operation
        is_update = (
            hasattr(self.parent, "instance") and self.parent.instance is not None
        )

        if self.field_name in dictionary:
            return dictionary[self.field_name]

        if is_update:
            # For updates, use empty to trigger validation
            return empty
        else:
            # For creates, field is optional - return empty list
            return []

    def run_validation(self, data=None):
        """Run normal validation - get_value handles the conditional requirement"""
        # Check if this is an update operation and field is required
        is_update = (
            hasattr(self.parent, "instance") and self.parent.instance is not None
        )

        # Handle the empty sentinel for required field in updates
        if data is empty and is_update:
            raise ValidationError("This field is required for updates.")

        # For empty data, return empty list
        if data is None or data == "" or data == []:
            return []

        return super().run_validation(data)

    def to_internal_value(self, data):
        """Convert input to list of media objects"""
        if not data:
            return []

        if isinstance(data, str):
            try:
                data = json.loads(data.strip())
            except (json.JSONDecodeError, ValueError) as e:
                raise ValidationError(f"Invalid JSON: {e}")
        elif not isinstance(data, list):
            raise ValidationError(
                f"Expected list or JSON string, got {type(data).__name__}"
            )

        result = []
        for i, item in enumerate(data):
            # Basic structure validation
            if not isinstance(item, dict):
                raise ValidationError(f"Item {i} must be an object")

            # Check required fields
            missing = self.REQUIRED_FIELDS - item.keys()
            if missing:
                raise ValidationError(f"Item {i} missing: {sorted(missing)}")

            # Type validation
            url = item["url"]
            media_type = item["type"]
            filename = item["filename"]
            size = item["size"]
            mime_type = item["mime_type"]

            if not isinstance(url, str) or not url.strip():
                raise ValidationError(f"Item {i}: url must be non-empty string")
            if media_type not in self.VALID_TYPES:
                raise ValidationError(f"Item {i}: type must be 'image' or 'video'")
            if not isinstance(filename, str) or not filename.strip():
                raise ValidationError(f"Item {i}: filename must be non-empty string")
            if not isinstance(size, int) or size <= 0:
                raise ValidationError(f"Item {i}: size must be positive integer")
            if not isinstance(mime_type, str) or not mime_type.strip():
                raise ValidationError(f"Item {i}: mime_type must be non-empty string")

            # Return only required fields
            result.append({field: item[field] for field in self.REQUIRED_FIELDS})

        return result

    def to_representation(self, value):
        return value or []


class UserSerializer(ModelSerializer):
    class Meta:
        model = User
        fields = ["name", "username", "date_joined"]


class SchoolSerializer(ModelSerializer):
    class Meta:
        model = School
        fields = ["name", "region"]


class UserRoleSerializer(ModelSerializer):
    class Meta:
        model = UserRole
        fields = ["name"]


class TeacherProfileSerializer(ModelSerializer):
    user = UserSerializer()
    school = SchoolSerializer()
    role = UserRoleSerializer()

    class Meta:
        model = TeacherProfile
        fields = [
            "id",
            "uuid",
            "cnic",
            "user",
            "joining_date",
            "school",
            "role",
            "is_active",
        ]


class PrincipalProfileSerializer(ModelSerializer):
    user = UserSerializer()
    school = SchoolSerializer()
    role = UserRoleSerializer()

    class Meta:
        model = PrincipalProfile
        fields = [
            "id",
            "uuid",
            "cnic",
            "user",
            "joining_date",
            "school",
            "role",
            "is_active",
        ]


class CoachProfileSerializer(ModelSerializer):
    user = UserSerializer()
    role = UserRoleSerializer()

    class Meta:
        model = CoachProfile
        fields = [
            "id",
            "uuid",
            "cnic",
            "user",
            "joining_date",
            "role",
            "is_active",
        ]


class AreaEducationOfficerProfileSerializer(ModelSerializer):
    user = UserSerializer()
    role = UserRoleSerializer()

    class Meta:
        model = AreaEducationOfficerProfile
        fields = [
            "id",
            "uuid",
            "cnic",
            "user",
            "joining_date",
            "role",
            "is_active",
        ]


class PollOptionSerializer(ModelSerializer):
    vote_count = SerializerMethodField()
    vote_percentage = SerializerMethodField()
    is_voted_by_user = SerializerMethodField()
    profile_type = ChoiceField(
        required=True,
        write_only=True,
        help_text="Specify the profile type: 'teacherprofile', 'principalprofile', or 'coachprofile'",
        choices=ProfileType.choices,
    )
    profile_id = IntegerField(
        required=True, write_only=True, help_text="Specify the profile ID"
    )

    class Meta:
        model = PollOption
        fields = [
            "id",
            "text",
            "order",
            "vote_count",
            "vote_percentage",
            "is_voted_by_user",
            "profile_type",
            "profile_id",
        ]
        read_only_fields = ["vote_count", "vote_percentage", "is_voted_by_user"]

    def get_vote_count(self, obj):
        return obj.vote_count

    def get_vote_percentage(self, obj):
        return obj.vote_percentage

    def get_is_voted_by_user(self, obj):
        """Check if the current user has voted for this poll option"""
        request = self.context.get("request")
        if not request or not hasattr(request, "user"):
            return False

        user = request.user

        profile_type = request.data.get("profile_type") or request.query_params.get(
            "profile_type"
        )
        profile_id = request.data.get("profile_id") or request.query_params.get(
            "profile_id"
        )

        profile = get_user_profile_by_type_and_id(user, profile_type, profile_id)

        content_type = ContentType.objects.get_for_model(profile.__class__)
        return obj.votes.filter(
            voter_profile_type=content_type, voter_profile_id=profile.id
        ).exists()


class PollSerializer(ModelSerializer):
    options = PollOptionSerializer(many=True, read_only=True)
    total_votes = SerializerMethodField()
    is_open = SerializerMethodField()

    class Meta:
        model = Poll
        fields = [
            "id",
            "question",
            "is_multiple_choice",
            "is_anonymous",
            "closes_at",
            "options",
            "total_votes",
            "is_open",
            "created",
        ]
        read_only_fields = ["total_votes", "is_open"]

    def get_total_votes(self, obj):
        return obj.total_votes

    def get_is_open(self, obj):
        return obj.is_open

    def validate(self, attrs):
        """Validate the entire poll data including options"""
        # Get options from the initial data since options field is read_only
        options_data = self.initial_data.get("options", [])

        if len(options_data) < 2:
            raise ValidationError("A poll must have at least 2 options.")
        if len(options_data) > 10:
            raise ValidationError("A poll cannot have more than 10 options.")
        # Store options data for use in create method
        attrs["_options_data"] = options_data
        return attrs

    def validate_closes_at(self, value):
        if value and value <= timezone.now():
            raise ValidationError("Poll closing time must be in the future.")
        return value

    def create(self, validated_data):
        options_data = validated_data.pop("_options_data", [])
        poll = Poll.objects.create(**validated_data)

        poll_options = []
        for i, option_data in enumerate(options_data):
            # Set order if not provided
            if "order" not in option_data:
                option_data["order"] = i
            poll_options.append(
                PollOption(
                    poll=poll, text=option_data["text"], order=option_data["order"]
                )
            )

        # Bulk create all options in one database call
        if poll_options:
            PollOption.objects.bulk_create(poll_options)

        return poll


class PostSerializer(ModelSerializer):
    media_files = ListField(
        child=FileField(),
        required=False,
        allow_empty=True,
        max_length=10,
        write_only=True,
    )
    media_to_keep = MediaToKeepField(write_only=True)
    profile_type = ChoiceField(
        required=True,
        write_only=True,
        help_text="Specify the profile type: 'teacherprofile', 'principalprofile', or 'coachprofile'",
        choices=ProfileType.choices,
    )
    profile_id = IntegerField(
        required=True, write_only=True, help_text="Specify the profile ID"
    )
    mentions = MentionsField(
        required=False,
        help_text="ProfileParticipant UUIDs to mention (single UUID, comma-separated UUIDs, or list)",
    )
    author_profile = SerializerMethodField()
    likes_count = SerializerMethodField()
    comments_count = SerializerMethodField()
    is_liked = SerializerMethodField()
    is_own_post = SerializerMethodField()
    poll = PollSerializer(required=False, allow_null=True, read_only=True)

    class Meta:
        model = Post
        fields = [
            "id",
            "title",
            "content",
            "media_attachments",
            "created",
            "modified",
            "media_files",
            "media_to_keep",
            "profile_type",
            "profile_id",
            "mentions",
            "author_profile",
            "likes_count",
            "comments_count",
            "is_liked",
            "is_own_post",
            "poll",
        ]
        read_only_fields = [
            "id",
            "created",
            "modified",
            "media_attachments",
            "author_profile_type",
            "author_profile_id",
            "poll",
            "is_own_post",
        ]

    def get_is_own_post(self, obj):
        """Check if the post belongs to the currently logged-in user"""
        request = self.context.get("request")
        user = request.user

        # Get profile_type and profile_id from request data or query params
        profile_type = request.data.get("profile_type") or request.query_params.get(
            "profile_type"
        )
        profile_id = request.data.get("profile_id") or request.query_params.get(
            "profile_id"
        )

        active_profile = get_user_profile_by_type_and_id(user, profile_type, profile_id)

        # Check if post author matches current user's active profile
        content_type = ContentType.objects.get_for_model(active_profile.__class__)
        return (
            obj.author_profile_type == content_type
            and obj.author_profile_id == active_profile.id
        )

    def get_comments_count(self, obj):
        """Get the total number of active comments for the post"""
        return obj.comments.filter(is_active=True).count()

    def get_likes_count(self, obj):
        """Get the total number of likes for the post"""
        return obj.likes.count()

    def get_is_liked(self, obj):
        """Check if the current user has liked the post"""
        request = self.context.get("request")
        user = request.user

        # Get profile_type and profile_id from request data or query params
        profile_type = request.data.get("profile_type") or request.query_params.get(
            "profile_type"
        )
        profile_id = request.data.get("profile_id") or request.query_params.get(
            "profile_id"
        )

        active_profile = get_user_profile_by_type_and_id(user, profile_type, profile_id)

        content_type = ContentType.objects.get_for_model(active_profile.__class__)
        return Like.objects.filter(
            post=obj, profile_type=content_type, profile_id=active_profile.id
        ).exists()

    def get_author_profile(self, obj):
        request = self.context.get("request")
        profile = obj.author_profile

        if isinstance(profile, TeacherProfile):
            return TeacherProfileSerializer(profile, context={"request": request}).data
        elif isinstance(profile, PrincipalProfile):
            return PrincipalProfileSerializer(
                profile, context={"request": request}
            ).data
        elif isinstance(profile, CoachProfile):
            return CoachProfileSerializer(profile, context={"request": request}).data
        elif isinstance(profile, AreaEducationOfficerProfile):
            return AreaEducationOfficerProfileSerializer(
                profile, context={"request": request}
            ).data

        return None

    def validate_media_files(self, value):
        """Validate media files."""
        if not value:
            return value

        if len(value) > 10:
            raise ValidationError("Maximum 10 media files allowed per post.")

        # Validate file types and sizes
        for file in value:
            # Check file size (10MB for images, 50MB for videos)
            # if file.size > 50 * 1024 * 1024:  # 50MB
            #     raise ValidationError(f"File {file.name} is too large. Maximum size is 50MB.")

            # Check file type
            allowed_types = [
                "image/jpeg",
                "image/png",
                "image/gif",
                "image/webp",
                "video/mp4",
                "video/avi",
                "video/mov",
                "video/mkv",
                "video/webm",
            ]
            if file.content_type not in allowed_types:
                raise ValidationError(f"File type {file.content_type} not allowed.")

        return value

    def validate(self, attrs):
        """Validate poll data if provided"""
        # Check if poll data is in initial_data
        if hasattr(self, "initial_data") and "poll" in self.initial_data:
            poll_data = self.initial_data["poll"]
            if poll_data:
                # Validate poll question
                if not poll_data.get("question"):
                    raise ValidationError(
                        {"poll": {"question": "This field is required."}}
                    )

                # Validate options
                options_data = poll_data.get("options", [])
                if len(options_data) < 2:
                    raise ValidationError(
                        {"poll": {"options": "A poll must have at least 2 options."}}
                    )
                if len(options_data) > 10:
                    raise ValidationError(
                        {
                            "poll": {
                                "options": "A poll cannot have more than 10 options."
                            }
                        }
                    )

                # Validate closes_at if provided
                closes_at = poll_data.get("closes_at")
                if closes_at:
                    from django.utils.dateparse import parse_datetime

                    if isinstance(closes_at, str):
                        closes_at = parse_datetime(closes_at)
                    if closes_at and closes_at <= timezone.now():
                        raise ValidationError(
                            {
                                "poll": {
                                    "closes_at": "Poll closing time must be in the future."
                                }
                            }
                        )

        return attrs

    def create(self, validated_data):
        """
        Create a new post with media attachments.
        """
        request = self.context.get("request")
        user = request.user

        profile_type = validated_data.pop("profile_type")
        profile_id = validated_data.pop("profile_id")
        mention_ids = validated_data.pop("mentions", [])

        # Get user's profile by type and ID using generic helper
        active_profile = get_user_profile_by_type_and_id(user, profile_type, profile_id)

        # Get poll data from initial_data (not validated_data since poll is read_only)
        poll_data = None
        if hasattr(self, "initial_data") and "poll" in self.initial_data:
            poll_data = self.initial_data["poll"]

        # Extract media files (not saved to model directly)
        media_files = validated_data.pop("media_files", [])
        validated_data.pop("media_to_keep")

        # Upload media files to S3 and get metadata
        media_attachments = []
        if media_files:
            uploader = CommunityMediaUploader()
            try:
                media_attachments = uploader.upload_files(media_files, user.id)
            except Exception as e:
                logger.error(f"Media upload failed for user {user.id}: {str(e)}")
                raise ValidationError("File upload failed. Please try again.")

        # Add the profile and media attachments to validated data
        validated_data["author_profile_type"] = ContentType.objects.get_for_model(
            active_profile
        )
        validated_data["author_profile_id"] = active_profile.id
        validated_data["media_attachments"] = media_attachments

        # Create post with transaction
        with transaction.atomic():
            post = Post.objects.create(**validated_data)
            if poll_data:
                # Extract options from poll_data
                options_data = poll_data.pop("options", [])

                # Create poll directly without using PollSerializer
                poll = Poll.objects.create(**poll_data)

                # Create options
                # Prepare poll options for bulk creation
                poll_options = []
                for i, option_data in enumerate(options_data):
                    if "order" not in option_data:
                        option_data["order"] = i
                    poll_options.append(
                        PollOption(
                            poll=poll,
                            text=option_data["text"],
                            order=option_data["order"],
                        )
                    )

                # Bulk create all options in one database call
                PollOption.objects.bulk_create(poll_options)

                # Link poll to post
                post.poll = poll
                post.save()

            logger.info(f"Post {post.id} created successfully for user {user.id}")

        # Create mentions asynchronously to improve API response time by not blocking the request
        # while processing notifications and sending WebSocket messages
        if mention_ids:
            content_type = ContentType.objects.get_for_model(post.__class__)
            author_content_type = ContentType.objects.get_for_model(
                active_profile.__class__
            )
            # Ensure task runs after transaction is committed
            # (Once the post is created)
            transaction.on_commit(
                lambda: create_mentions_and_notifications_async.delay(
                    content_type.id,
                    post.id,
                    mention_ids,
                    author_content_type.id,
                    active_profile.id,
                    post.id,
                )
            )

        return post

    def update(self, instance, validated_data):
        """
        Update an existing post with media management.
        """
        request = self.context.get("request")
        user = request.user

        profile_type = validated_data.pop("profile_type", None)
        profile_id = validated_data.pop("profile_id", None)
        mention_ids = validated_data.pop("mentions", None)

        active_profile = None

        # Verify user has permission to edit this post
        if profile_type and profile_id:
            active_profile = get_user_profile_by_type_and_id(
                user, profile_type, profile_id
            )
            content_type = ContentType.objects.get_for_model(active_profile.__class__)

            if (
                instance.author_profile_type != content_type
                or instance.author_profile_id != active_profile.id
            ):
                raise ValidationError("You don't have permission to edit this post.")

        # Handle media management - upload new files and keep existing based on media_to_keep field
        media_files = validated_data.pop("media_files", [])
        media_to_keep = validated_data.pop("media_to_keep", [])

        current_media = media_to_keep.copy()

        if media_files:
            uploader = CommunityMediaUploader()
            try:
                new_media_attachments = uploader.upload_files(media_files, user.id)
                current_media.extend(new_media_attachments)
            except Exception as e:
                logger.error(f"Media upload failed for user {user.id}: {str(e)}")
                raise ValidationError("File upload failed. Please try again.")

        validated_data["media_attachments"] = current_media

        # Update other fields
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        if mention_ids is not None:
            profile_for_mentions = active_profile or instance.author_profile
            content_type_id = ContentType.objects.get_for_model(Post).id
            author_content_type_id = instance.author_profile_type.id
            update_mentions_and_notifications_async.delay(
                content_type_id,
                instance.id,
                mention_ids,
                author_content_type_id,
                profile_for_mentions.id,
            )

        logger.info(f"Post {instance.id} updated successfully for user {user.id}")
        return instance


class LikeSerializer(ModelSerializer):
    name = SerializerMethodField()
    profile_type = SerializerMethodField()
    role = SerializerMethodField()
    school_name = SerializerMethodField()

    class Meta:
        model = Like
        fields = [
            "id",
            "post",
            "name",
            "profile_type",
            "role",
            "school_name",
            "created",
        ]
        read_only_fields = [
            "id",
            "name",
            "profile_type",
            "role",
            "school_name",
            "created",
        ]

    def get_name(self, obj):
        """Get the name of the user who liked the post"""
        if obj.profile and hasattr(obj.profile, "user"):
            return obj.profile.user.name
        return "Unknown User"

    def get_profile_type(self, obj):
        """Get the type of profile (teacher, principal, etc.)"""
        if obj.profile_type:
            model_name = obj.profile_type.model
            # Map Django model names to consistent format
            model_mapping = {
                "teacherprofile": ProfileType.TEACHER,
                "principalprofile": ProfileType.PRINCIPAL,
                "coachprofile": ProfileType.COACH,
                "areaeducationofficerprofile": ProfileType.AREA_EDUCATION_OFFICER,
            }
            return model_mapping.get(model_name, model_name)
        return "unknown"

    def get_role(self, obj):
        """Get the role of the user"""
        if obj.profile and hasattr(obj.profile, "role"):
            return obj.profile.role.name if obj.profile.role else "No Role"
        return "Unknown Role"

    def get_school_name(self, obj):
        """Get the school name of the user"""
        if obj.profile and hasattr(obj.profile, "school"):
            return obj.profile.school.name if obj.profile.school else "No School"
        return "niete"


class CommentSerializer(ModelSerializer):
    profile_type = ChoiceField(
        required=True,
        write_only=True,
        help_text="Specify the profile type: 'teacher_profile', 'principal_profile', or 'coach_profile'",
        choices=ProfileType.choices,
    )
    profile_id = IntegerField(
        required=True, write_only=True, help_text="Specify the profile ID"
    )
    mentions = MentionsField(
        required=False,
        help_text="ProfileParticipant UUIDs to mention (single UUID, comma-separated UUIDs, or list)",
    )
    name = SerializerMethodField()
    role = SerializerMethodField()
    school_name = SerializerMethodField()
    is_own_comment = SerializerMethodField()

    class Meta:
        model = Comment
        fields = [
            "id",
            "post",
            "content",
            "profile_type",
            "profile_id",
            "mentions",
            "name",
            "role",
            "school_name",
            "is_own_comment",
            "created",
        ]
        read_only_fields = [
            "id",
            "name",
            "role",
            "school_name",
            "is_own_comment",
            "created",
        ]

    def get_is_own_comment(self, obj):
        """Check if comment belongs to current user"""
        request = self.context.get("request")
        user = request.user

        # Get profile_type and profile_id from request data or query params
        profile_type = request.data.get("profile_type") or request.query_params.get(
            "profile_type"
        )
        profile_id = request.data.get("profile_id") or request.query_params.get(
            "profile_id"
        )

        # Get user's profile using the utility function (handles all validation)
        active_profile = get_user_profile_by_type_and_id(user, profile_type, profile_id)

        # Check if comment author matches current user's active profile
        content_type = ContentType.objects.get_for_model(active_profile.__class__)
        return (
            obj.author_profile_type == content_type
            and obj.author_profile_id == active_profile.id
        )

    def get_name(self, obj):
        """Get the name of the comment author"""
        if obj.author_profile and hasattr(obj.author_profile, "user"):
            return obj.author_profile.user.name
        return "Unknown User"

    def get_role(self, obj):
        """Get the role of the comment author"""
        if obj.author_profile and hasattr(obj.author_profile, "role"):
            return (
                obj.author_profile.role.name if obj.author_profile.role else "No Role"
            )
        return "Unknown Role"

    def get_school_name(self, obj):
        """Get the school name of the comment author"""
        if obj.author_profile and hasattr(obj.author_profile, "school"):
            return (
                obj.author_profile.school.name
                if obj.author_profile.school
                else "No School"
            )
        return "niete"

    def create(self, validated_data):
        """Create a new comment with author profile"""
        request = self.context.get("request")
        user = request.user

        profile_type = validated_data.pop("profile_type")
        profile_id = validated_data.pop("profile_id")
        mention_ids = validated_data.pop("mentions", [])

        # Get user's profile by type and ID using generic helper
        active_profile = get_user_profile_by_type_and_id(user, profile_type, profile_id)

        # Add the profile to validated data
        validated_data["author_profile_type"] = ContentType.objects.get_for_model(
            active_profile
        )
        validated_data["author_profile_id"] = active_profile.id

        with transaction.atomic():
            comment = Comment.objects.create(**validated_data)

        # Create mentions asynchronously to improve API response time by not blocking the request
        # while processing notifications and sending WebSocket messages
        if mention_ids:
            content_type = ContentType.objects.get_for_model(comment.__class__)
            author_content_type = ContentType.objects.get_for_model(
                active_profile.__class__
            )
            # Ensuring task runs after transaction is committed
            transaction.on_commit(
                lambda: create_mentions_and_notifications_async.delay(
                    content_type.id,
                    comment.id,
                    mention_ids,
                    author_content_type.id,
                    active_profile.id,
                    comment.post_id,
                )
            )

        return comment

    def update(self, instance, validated_data):
        """Update an existing comment"""
        request = self.context.get("request")
        user = request.user

        profile_type = validated_data.pop("profile_type", None)
        profile_id = validated_data.pop("profile_id", None)
        mention_ids = validated_data.pop("mentions", None)

        active_profile = None

        if profile_type and profile_id:
            active_profile = get_user_profile_by_type_and_id(
                user, profile_type, profile_id
            )
            content_type = ContentType.objects.get_for_model(active_profile.__class__)

            if (
                instance.author_profile_type != content_type
                or instance.author_profile_id != active_profile.id
            ):
                raise ValidationError("You don't have permission to edit this comment.")

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        # Update mentions asynchronously if provided
        if mention_ids is not None:
            profile_for_mentions = active_profile or instance.author_profile

            content_type_id = ContentType.objects.get_for_model(Comment).id
            author_content_type_id = instance.author_profile_type.id
            update_mentions_and_notifications_async.delay(
                content_type_id,
                instance.id,
                mention_ids,
                author_content_type_id,
                profile_for_mentions.id,
            )

        return instance


class CommunityNotificationSerializer(ModelSerializer):
    actor_name = SerializerMethodField()
    post_title = SerializerMethodField()
    comment_content = SerializerMethodField()

    class Meta:
        model = CommunityNotification
        fields = [
            "id",
            "notification_type",
            "actor_name",
            "post_title",
            "comment_content",
            "is_read",
            "created",
            "post",
            "comment",
        ]
        read_only_fields = ["created"]

    def get_actor_name(self, obj):
        """Get the name of the user who performed the action"""
        if obj.actor_profile and hasattr(obj.actor_profile, "user"):
            return obj.actor_profile.user.name
        return "Unknown User"

    def get_post_title(self, obj):
        """Get the post title or content preview"""
        if obj.post:
            if obj.post.title:
                return obj.post.title
            elif obj.post.content:
                return (
                    obj.post.content[:50] + "..."
                    if len(obj.post.content) > 50
                    else obj.post.content
                )
        return "Unknown Post"

    def get_comment_content(self, obj):
        """Get comment content if this is a comment notification"""
        if obj.comment and obj.comment.content:
            content = obj.comment.content
            return content[:50] + "..." if len(content) > 50 else content
        return None


class UserSearchSerializer(ModelSerializer):
    profiles = SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "name",
            "username",
            "profiles",
        ]

    def _get_school_info(self, profile):
        """Extract school name and region from school-based profiles"""
        if not (hasattr(profile, "school") and profile.school):
            return None, None

        school_name = profile.school.name
        region = None

        if hasattr(profile.school, "region") and profile.school.region:
            region = (
                profile.school.region.name
                if hasattr(profile.school.region, "name")
                else str(profile.school.region)
            )

        return school_name, region

    def _get_school_group_info(self, profile):
        """Extract region from school_group-based profiles"""
        if hasattr(profile, "school_group") and profile.school_group:
            return profile.school_group.name
        return None

    def _build_profile_data(self, profile, profile_type, location_attr):
        """Build profile data dictionary for a single profile"""

        # Get ProfileParticipant ID for this profile
        content_type = ContentType.objects.get_for_model(profile.__class__)
        participant = ProfileParticipant.objects.filter(
            content_type=content_type, object_id=profile.id
        ).first()

        profile_data = {
            "profile_type": profile_type,
            "profile_id": profile.id,
            "participant_id": str(participant.id) if participant else None,
            "school_name": None,
            "region": None,
        }

        if location_attr == "school":
            school_name, region = self._get_school_info(profile)
            profile_data.update({"school_name": school_name, "region": region})
        elif location_attr == "school_group":
            region = self._get_school_group_info(profile)
            profile_data["region"] = region

        return profile_data

    def get_profiles(self, obj):
        """Get all active profiles for the user"""
        profile_checks = [
            ("principalprofiles", ProfileType.PRINCIPAL, "school"),
            ("teacherprofiles", ProfileType.TEACHER, "school"),
            (
                "areaeducationofficerprofiles",
                ProfileType.AREA_EDUCATION_OFFICER,
                "school_group",
            ),
            ("coachprofiles", ProfileType.COACH, None),
        ]

        profiles = []
        for attr, profile_type, location_attr in profile_checks:
            if not hasattr(obj, attr):
                continue

            all_profiles = getattr(obj, attr).all()
            for profile in all_profiles:
                profile_data = self._build_profile_data(
                    profile, profile_type, location_attr
                )
                profiles.append(profile_data)

        return profiles
