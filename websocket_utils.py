import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from taleemabad_core.apps.community.api.serializers import (
    CommunityNotificationSerializer,
)
from taleemabad_core.apps.community.enums import ProfileType
from taleemabad_core.apps.community.utils import get_unread_notification_count
from taleemabad_core.apps.users.models import (
    AreaEducationOfficerProfile,
    CoachProfile,
    PrincipalProfile,
    TeacherProfile,
)

logger = logging.getLogger(__name__)


def send_realtime_notification(notification_instance):
    """Send real-time notification via WebSocket"""
    try:
        channel_layer = get_channel_layer()
        if not channel_layer:
            logger.warning(
                "Channel layer not available, WebSocket notification skipped"
            )
            return

        serializer = CommunityNotificationSerializer(notification_instance)

        # Get recipient info
        profile_type = notification_instance.recipient_profile_type.model.lower()
        profile_id = notification_instance.recipient_profile_id
        group_name = f"notifications_{profile_type}_{profile_id}"

        # Send to WebSocket group
        async_to_sync(channel_layer.group_send)(
            group_name, {"type": "notification_message", "data": serializer.data}
        )
        logger.debug(
            f"Notification sent to WebSocket group: {group_name}, notification_id: {notification_instance.id}"
        )

    except Exception as e:
        notification_id = getattr(notification_instance, "id", None)
        logger.error(
            f"Failed to send WebSocket notification: {str(e)}, notification_id: {notification_id}"
        )


def send_realtime_unread_count_update(profile_type, profile_id):
    """Send updated unread count via WebSocket"""
    try:
        channel_layer = get_channel_layer()
        if not channel_layer:
            logger.warning(
                "Channel layer not available, unread count WebSocket update skipped"
            )
            return

        profile_models = {
            ProfileType.TEACHER: TeacherProfile,
            ProfileType.PRINCIPAL: PrincipalProfile,
            ProfileType.COACH: CoachProfile,
            ProfileType.AREA_EDUCATION_OFFICER: AreaEducationOfficerProfile,
        }

        ProfileModel = profile_models.get(profile_type.lower())
        if not ProfileModel:
            logger.warning(
                f"Unknown profile type for unread count update: {profile_type}"
            )
            return

        # Get unread count
        unread_count = get_unread_notification_count(ProfileModel, profile_id)
        group_name = f"notifications_{profile_type}_{profile_id}"

        # Send to WebSocket group
        async_to_sync(channel_layer.group_send)(
            group_name,
            {
                "type": "notification_message",
                "data": {"unread_count": unread_count, "type": "unread_count_update"},
            },
        )
        logger.debug(
            f"Unread count update sent to WebSocket group: {group_name}, count: {unread_count}"
        )

    except Exception as e:
        logger.error(
            f"Failed to send unread count WebSocket update: {str(e)}, profile: {profile_type}_{profile_id}"
        )
