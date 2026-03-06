"""
Celery tasks for community app - handles async mention and notification operations
"""
import logging

from celery import shared_task
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

from taleemabad_core.apps.community.enums import NotificationTypes
from taleemabad_core.apps.community.models import (
    Comment,
    CommunityNotification,
    Mention,
    Post,
)
from taleemabad_core.apps.users.models import ProfileParticipant

logger = logging.getLogger(__name__)


def _send_realtime_notifications(notifications):
    """Send WebSocket notifications for a list of notification objects"""
    from taleemabad_core.apps.community.websocket_utils import (
        send_realtime_notification,
    )

    for notification in notifications:
        try:
            send_realtime_notification(notification)
        except Exception as e:
            logger.error(
                f"WebSocket notification failed for notification {notification.id}: {str(e)}"
            )


def _create_mentions(content_type, content_id, mention_ids):
    """Bulk create mention records"""
    mentions = [
        Mention(
            content_type=content_type,
            content_id=content_id,
            mentioned_participant_id=participant_id,
        )
        for participant_id in mention_ids
    ]
    return Mention.objects.bulk_create(mentions)


def _create_notifications(
    participants, post_id, comment_id, author_content_type, author_profile_id
):
    """Bulk create notification records using direct post_id and optional comment_id"""
    try:
        post = Post.objects.get(id=post_id, is_active=True)

        comment = None
        if comment_id:
            comment = Comment.objects.get(id=comment_id, is_active=True)

    except Post.DoesNotExist:
        logger.error(f"Post {post_id} not found for notification creation")
        return []
    except Comment.DoesNotExist:
        logger.error(f"Comment {comment_id} not found for notification creation")
        return []
    except Exception as e:
        logger.error(f"Error fetching objects for notification: {str(e)}")
        return []

    notifications = []
    for participant in participants:
        participant_ct = ContentType.objects.get_for_model(
            participant.profile.__class__
        )

        # Skip self-mentions notifications
        if (
            participant_ct == author_content_type
            and participant.object_id == author_profile_id
        ):
            continue

        notifications.append(
            CommunityNotification(
                recipient_profile_type=participant_ct,
                recipient_profile_id=participant.object_id,
                actor_profile_type=author_content_type,
                actor_profile_id=author_profile_id,
                notification_type=NotificationTypes.MENTION,
                post=post,
                comment=comment,
            )
        )

    return CommunityNotification.objects.bulk_create(notifications)


def _delete_mentions_and_notifications(
    content_type, content_id, participant_ids_to_remove, post_id=None
):
    """Delete mention and notification records for removed participants"""

    Mention.objects.filter(
        content_type=content_type,
        content_id=content_id,
        mentioned_participant_id__in=participant_ids_to_remove,
    ).delete()

    participants = ProfileParticipant.objects.filter(
        id__in=participant_ids_to_remove
    ).select_related("content_type")

    profile_classes = {participant.profile.__class__ for participant in participants}
    content_type_cache = {
        cls: ContentType.objects.get_for_model(cls) for cls in profile_classes
    }

    notification_query = Q()
    for participant in participants:
        participant_ct = content_type_cache[participant.profile.__class__]
        notification_query |= Q(
            recipient_profile_type=participant_ct,
            recipient_profile_id=participant.object_id,
        )

    if not notification_query:
        return

    try:
        if post_id:
            actual_post_id = post_id
            comment_id = content_id if content_type.model_class() == Comment else None
        else:
            if content_type.model_class() == Comment:
                comment = Comment.objects.select_related("post").get(id=content_id)
                actual_post_id = comment.post_id
                comment_id = content_id
            else:
                actual_post_id = content_id
                comment_id = None

        post = Post.objects.get(id=actual_post_id, is_active=True)

    except (Post.DoesNotExist, Comment.DoesNotExist) as e:
        logger.error(f"Object not found for deletion: {str(e)}")
        return
    except Exception as e:
        logger.error(f"Error fetching objects for deletion: {str(e)}")
        return

    query = CommunityNotification.objects.filter(
        notification_query,
        notification_type=NotificationTypes.MENTION,
        post=post,
    )

    if comment_id:
        query = query.filter(comment_id=comment_id)
    else:
        query = query.filter(comment__isnull=True)

    deleted_count = query.delete()[0]
    logger.info(f"Deleted {deleted_count} notifications for removed mentions")


@shared_task(name="create_mentions_and_notifications_async", bind=True, max_retries=3)
def create_mentions_and_notifications_async(
    self,
    content_type_id,
    content_id,
    mention_ids,
    author_profile_type_id,
    author_profile_id,
    post_id=None,
):
    """
    Create mentions and notifications asynchronously.

    Args:
        content_type_id: ContentType ID of Post or Comment
        content_id: ID of the content object
        mention_ids: List of ProfileParticipant UUIDs
        author_profile_type_id: ContentType ID of author's profile
        author_profile_id: ID of author's profile
        post_id: Direct post ID (preferred over fetching from content object)
    """
    if not mention_ids:
        return

    try:
        content_type = ContentType.objects.get(id=content_type_id)
        author_content_type = ContentType.objects.get(id=author_profile_type_id)

        _create_mentions(content_type, content_id, mention_ids)

        if post_id:
            actual_post_id = post_id
            comment_id = content_id if content_type.model_class() == Comment else None
        else:
            if content_type.model_class() == Comment:
                comment = Comment.objects.select_related("post").get(id=content_id)
                actual_post_id = comment.post_id
                comment_id = content_id
            else:
                actual_post_id = content_id
                comment_id = None

        participants = ProfileParticipant.objects.filter(id__in=mention_ids)
        notifications = _create_notifications(
            participants,
            actual_post_id,
            comment_id,
            author_content_type,
            author_profile_id,
        )

        if notifications:
            _send_realtime_notifications(notifications)

        logger.info(
            f"Created {len(mention_ids)} mentions and {len(notifications)} notifications "
            f"for {content_type.model} {content_id}"
        )

    except Exception as e:
        logger.error(
            f"Failed to create mentions for {content_type_id}/{content_id}: {str(e)}"
        )
        # Retry the task with exponential backoff + jitter, capped at 60 seconds
        if self.request.retries < self.max_retries:
            import random

            base_delay = min(2**self.request.retries, 60)
            jitter = random.uniform(0.5, 1.5)
            delay = int(base_delay * jitter)
            raise self.retry(countdown=delay, exc=e)
        raise


@shared_task(name="update_mentions_and_notifications_async", bind=True, max_retries=3)
def update_mentions_and_notifications_async(
    self,
    content_type_id,
    content_id,
    new_mention_ids,
    author_profile_type_id,
    author_profile_id,
):
    """
    Update mentions and notifications asynchronously.

    Args:
        content_type_id: ContentType ID of Post or Comment
        content_id: ID of the content object
        new_mention_ids: Updated list of ProfileParticipant UUIDs
        author_profile_type_id: ContentType ID of author's profile
        author_profile_id: ID of author's profile
    """
    try:
        content_type = ContentType.objects.get(id=content_type_id)
        author_content_type = ContentType.objects.get(id=author_profile_type_id)

        # Get existing mentions
        existing_mentions = Mention.objects.filter(
            content_type=content_type, content_id=content_id
        ).values_list("mentioned_participant_id", flat=True)

        existing_ids = {str(mid) for mid in existing_mentions}
        new_ids = {str(uid) for uid in new_mention_ids} if new_mention_ids else set()

        ids_to_remove = existing_ids - new_ids
        ids_to_add = new_ids - existing_ids

        # Remove old mentions and notifications
        if ids_to_remove:
            _delete_mentions_and_notifications(
                content_type, content_id, list(ids_to_remove)
            )
            logger.info(
                f"Removed {len(ids_to_remove)} mentions from {content_type.model} {content_id}"
            )

        # Add new mentions and notifications
        if ids_to_add:
            _create_mentions(content_type, content_id, list(ids_to_add))

            participants = ProfileParticipant.objects.filter(id__in=ids_to_add)

            if content_type.model_class() == Comment:
                comment = Comment.objects.select_related("post").get(id=content_id)
                actual_post_id = comment.post_id
                comment_id = content_id
            else:
                actual_post_id = content_id
                comment_id = None

            notifications = _create_notifications(
                participants,
                actual_post_id,
                comment_id,
                author_content_type,
                author_profile_id,
            )

            if notifications:
                _send_realtime_notifications(notifications)

            logger.info(
                f"Added {len(ids_to_add)} new mentions to {content_type.model} {content_id}"
            )

        logger.info(f"Updated mentions for {content_type.model} {content_id}")

    except Exception as e:
        logger.error(
            f"Failed to update mentions for {content_type_id}/{content_id}: {str(e)}"
        )
        # Retry the task with exponential backoff + jitter, capped at 60 seconds
        if self.request.retries < self.max_retries:
            import random

            base_delay = min(2**self.request.retries, 60)
            jitter = random.uniform(0.5, 1.5)
            delay = int(base_delay * jitter)
            raise self.retry(countdown=delay, exc=e)
        raise
