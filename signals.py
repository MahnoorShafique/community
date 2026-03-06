import logging

from django.db.models.signals import post_delete, post_save
from django.dispatch import Signal, receiver

from taleemabad_core.apps.community.enums import NotificationTypes
from taleemabad_core.apps.community.models import (
    Comment,
    CommunityNotification,
    Like,
    Post,
)
from taleemabad_core.apps.community.websocket_utils import send_realtime_notification

logger = logging.getLogger(__name__)

# Custom signal for bulk poll votes
poll_votes_bulk_created = Signal()


@receiver(post_save, sender=Like)
def create_like_notification(sender, instance, created, **kwargs):
    """Create notification when someone likes a post"""
    if created:
        # Don't notify if user likes their own post
        if (
            instance.post.author_profile_type != instance.profile_type
            or instance.post.author_profile_id != instance.profile_id
        ):
            notification = CommunityNotification.objects.create(
                recipient_profile_type=instance.post.author_profile_type,
                recipient_profile_id=instance.post.author_profile_id,
                actor_profile_type=instance.profile_type,
                actor_profile_id=instance.profile_id,
                notification_type=NotificationTypes.LIKE,
                post=instance.post,
            )

            # Send real-time notification
            try:
                send_realtime_notification(notification)
            except Exception as e:
                logger.error(
                    f"Failed to send real-time like notification: {str(e)}, notification_id: {notification.id}"
                )


@receiver(post_save, sender=Comment)
def create_comment_notification(sender, instance, created, **kwargs):
    """Create notification when someone comments on a post"""
    if created:
        # Don't notify if user comments on their own post
        if (
            instance.post.author_profile_type != instance.author_profile_type
            or instance.post.author_profile_id != instance.author_profile_id
        ):
            notification = CommunityNotification.objects.create(
                recipient_profile_type=instance.post.author_profile_type,
                recipient_profile_id=instance.post.author_profile_id,
                actor_profile_type=instance.author_profile_type,
                actor_profile_id=instance.author_profile_id,
                notification_type=NotificationTypes.COMMENT,
                post=instance.post,
                comment=instance,
            )
            # Send real-time notification
            try:
                send_realtime_notification(notification)
            except Exception as e:
                logger.error(
                    f"Failed to send real-time comment notification: {str(e)}, notification_id: {notification.id}"
                )


@receiver(post_delete, sender=Like)
def cleanup_like_notification(sender, instance, **kwargs):
    """Clean up notification when a like is removed"""
    CommunityNotification.objects.filter(
        recipient_profile_type=instance.post.author_profile_type,
        recipient_profile_id=instance.post.author_profile_id,
        actor_profile_type=instance.profile_type,
        actor_profile_id=instance.profile_id,
        notification_type=NotificationTypes.LIKE,
        post=instance.post,
    ).delete()


@receiver(post_save, sender=Comment)
def cleanup_comment_notification_on_soft_delete(sender, instance, **kwargs):
    """Clean up notification when a comment is soft deleted (is_active=False)"""

    if not kwargs.get("created", False) and not instance.is_active:
        CommunityNotification.objects.filter(
            recipient_profile_type=instance.post.author_profile_type,
            recipient_profile_id=instance.post.author_profile_id,
            actor_profile_type=instance.author_profile_type,
            actor_profile_id=instance.author_profile_id,
            notification_type=NotificationTypes.COMMENT,
            post=instance.post,
            comment=instance,
        ).delete()


@receiver(poll_votes_bulk_created)
def handle_bulk_poll_votes(
    sender, post_id, voter_profile_type, voter_profile_id, **kwargs
):
    """Handle notifications for bulk created poll votes - creates single notification per poll"""

    try:
        post = Post.objects.get(id=post_id)

        # Don't notify if user votes on their own poll
        if (
            post.author_profile_type != voter_profile_type
            or post.author_profile_id != voter_profile_id
        ):
            notification, created = CommunityNotification.objects.get_or_create(
                recipient_profile_type=post.author_profile_type,
                recipient_profile_id=post.author_profile_id,
                actor_profile_type=voter_profile_type,
                actor_profile_id=voter_profile_id,
                notification_type=NotificationTypes.POLL_VOTE,
                post=post,
            )

            if created:
                try:
                    send_realtime_notification(notification)
                except Exception as e:
                    logger.error(
                        f"Failed to send real-time poll vote notification: {str(e)}, notification_id: {notification.id}"
                    )

    except Post.DoesNotExist:
        logger.error(f"Post {post_id} not found for poll vote notification")
    except Exception as e:
        logger.error(f"Error creating poll vote notification: {str(e)}")
