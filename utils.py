"""
Utility functions for community app
"""
import logging

from django.contrib.contenttypes.models import ContentType
from rest_framework.exceptions import ValidationError

from taleemabad_core.apps.community.enums import ProfileType
from taleemabad_core.apps.community.models import CommunityNotification
from taleemabad_core.apps.users.models import (
    AreaEducationOfficerProfile,
    CoachProfile,
    PrincipalProfile,
    TeacherProfile,
)

logger = logging.getLogger(__name__)


def get_user_profile_by_type_and_id(user, profile_type, profile_id):
    """
    Generic utility function to get user's profile by type and ID with comprehensive validation.

    Args:
        user: The user object
        profile_type: The profile type from ProfileType enum (string)
        profile_id: The ID of the profile (string or integer)

    Returns:
        The active profile object

    Raises:
        ValidationError: If any validation fails with detailed error messages
    """
    if not profile_type:
        raise ValidationError(
            {
                "profile_type": "This field is required. Please provide 'profile_type' in request data or query params"
            }
        )

    if not profile_id:
        raise ValidationError(
            {
                "profile_id": "This field is required. Please provide 'profile_id' in request data or query params."
            }
        )

    if profile_type not in ProfileType.values:
        raise ValidationError(
            {
                "profile_type": f"Invalid profile type: '{profile_type}'. Expected one of: {ProfileType.values}"
            }
        )

    try:
        profile_id = int(profile_id)
    except (ValueError, TypeError):
        raise ValidationError(
            {
                "profile_id": f"Invalid profile_id: '{profile_id}'. Must be a valid integer."
            }
        )

    # Get user's profile by type and ID
    profile_mapping = {
        ProfileType.TEACHER: (TeacherProfile, user.teacherprofiles),
        ProfileType.PRINCIPAL: (PrincipalProfile, user.principalprofiles),
        ProfileType.COACH: (CoachProfile, user.coachprofiles),
        ProfileType.AREA_EDUCATION_OFFICER: (
            AreaEducationOfficerProfile,
            user.areaeducationofficerprofiles,
        ),
    }

    profile_model, user_profiles = profile_mapping[profile_type]
    try:
        active_profile = user_profiles.get(id=profile_id, is_active=True)
        return active_profile
    except profile_model.DoesNotExist:
        all_user_profiles = user_profiles.all()
        active_user_profiles = user_profiles.filter(is_active=True)
        raise ValidationError(
            {
                "profile_id": f"No active {profile_type} found with id {profile_id} for user id {user.id}. "
                f"User has {all_user_profiles.count()} total {profile_type}(s), "
                f"{active_user_profiles.count()} active ones. "
                f"Active profile IDs: {list(active_user_profiles.values_list('id', flat=True))}"
            }
        )


def mark_notifications_as_read(profile_type, profile_id, notification_ids=None):
    """Mark specific notifications or all notifications for a profile as read"""
    content_type = ContentType.objects.get_for_model(profile_type)
    queryset = CommunityNotification.objects.filter(
        recipient_profile_type=content_type,
        recipient_profile_id=profile_id,
        is_read=False,
    )

    if notification_ids:
        queryset = queryset.filter(id__in=notification_ids)

    return queryset.update(is_read=True)


def get_unread_notification_count(profile_type, profile_id):
    """Get count of unread notifications for a profile"""
    content_type = ContentType.objects.get_for_model(profile_type)
    return CommunityNotification.objects.filter(
        recipient_profile_type=content_type,
        recipient_profile_id=profile_id,
        is_read=False,
    ).count()
