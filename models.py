from django.contrib.auth import get_user_model
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db.models import (
    CASCADE,
    BooleanField,
    CharField,
    DateTimeField,
    ForeignKey,
    IntegerField,
    JSONField,
    PositiveIntegerField,
    TextField,
)
from django.utils.translation import gettext_lazy as _

from taleemabad_core.apps.community.enums import NotificationTypes
from taleemabad_core.apps.core.models import SoftDeleteAuditableMixin
from taleemabad_core.apps.users.models import ProfileParticipant

User = get_user_model()


class Post(SoftDeleteAuditableMixin):
    title = CharField(max_length=200, blank=True, null=True)
    content = TextField(_("Post Content"), blank=True, null=True)

    author_profile_type = ForeignKey(ContentType, on_delete=CASCADE)
    author_profile_id = PositiveIntegerField()
    author_profile = GenericForeignKey("author_profile_type", "author_profile_id")

    media_attachments = JSONField(default=list, blank=True, null=True)
    poll = ForeignKey(
        "Poll", on_delete=CASCADE, blank=True, null=True, related_name="post"
    )

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return self.title or f"Post by profile {self.author_profile_id}"


class Comment(SoftDeleteAuditableMixin):
    post = ForeignKey(Post, on_delete=CASCADE, related_name="comments")
    content = TextField(_("Comment Content"))

    author_profile_type = ForeignKey(ContentType, on_delete=CASCADE)
    author_profile_id = PositiveIntegerField()
    author_profile = GenericForeignKey("author_profile_type", "author_profile_id")

    parent_comment = ForeignKey(
        "self", on_delete=CASCADE, null=True, blank=True, related_name="replies"
    )

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return f"Comment by profile {self.author_profile_id}"


class Like(SoftDeleteAuditableMixin):
    post = ForeignKey(Post, on_delete=CASCADE, related_name="likes")

    profile_type = ForeignKey(ContentType, on_delete=CASCADE)
    profile_id = PositiveIntegerField()
    profile = GenericForeignKey("profile_type", "profile_id")

    class Meta:
        unique_together = [["post", "profile_type", "profile_id"]]

    def __str__(self):
        return f"Profile {self.profile_id} liked {self.post.title or 'post'}"


class Poll(SoftDeleteAuditableMixin):
    """Poll model for community polls"""

    question = TextField(_("Poll Question"))

    # Poll settings
    is_multiple_choice = BooleanField(
        default=False, help_text=_("Allow users to select multiple options")
    )
    is_anonymous = BooleanField(
        default=False, help_text=_("Hide voter names from results")
    )
    closes_at = DateTimeField(
        null=True,
        blank=True,
        help_text=_("Poll closing datetime. Leave empty for no expiry"),
    )

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return f"Poll: {self.question[:50]}..."

    @property
    def is_open(self):
        """Check if poll is still open (not closed/expired)"""
        if not self.closes_at:
            return True
        from django.utils import timezone

        return timezone.now() < self.closes_at

    @property
    def total_votes(self):
        """Get total number of votes across all options"""
        return PollVote.objects.filter(poll_option__poll=self).count()


class PollOption(SoftDeleteAuditableMixin):
    """Poll option/choice model"""

    poll = ForeignKey(Poll, on_delete=CASCADE, related_name="options")
    text = CharField(max_length=200, help_text=_("Option text"))
    order = IntegerField(default=0, help_text=_("Display order"))

    class Meta:
        ordering = ["order", "created"]
        unique_together = [["poll", "order"]]

    def __str__(self):
        return f"{self.poll.question[:30]}... - {self.text}"

    @property
    def vote_count(self):
        """Get number of votes for this option"""
        return self.votes.count()

    @property
    def vote_percentage(self):
        """Get percentage of votes for this option"""
        total = self.poll.total_votes
        if total == 0:
            return 0
        return round((self.vote_count / total) * 100, 2)


class PollVote(SoftDeleteAuditableMixin):
    """Poll vote model"""

    poll_option = ForeignKey(PollOption, on_delete=CASCADE, related_name="votes")

    # Voter info (same pattern as Like/Comment models)
    voter_profile_type = ForeignKey(ContentType, on_delete=CASCADE)
    voter_profile_id = PositiveIntegerField()
    voter_profile = GenericForeignKey("voter_profile_type", "voter_profile_id")

    class Meta:
        unique_together = [["poll_option", "voter_profile_type", "voter_profile_id"]]
        ordering = ["-created"]

    def __str__(self):
        return f"Vote by profile {self.voter_profile_id} for {self.poll_option.text}"

    def save(self, *args, **kwargs):
        # Ensure user can't vote for multiple options in single-choice polls
        if not self.poll_option.poll.is_multiple_choice:
            # Delete any existing votes from this user for this poll if he has change the vote
            existing_votes = PollVote.objects.filter(
                poll_option__poll=self.poll_option.poll,
                voter_profile_type=self.voter_profile_type,
                voter_profile_id=self.voter_profile_id,
            ).exclude(pk=self.pk if self.pk else None)
            existing_votes.delete()

        super().save(*args, **kwargs)

    @property
    def poll(self):
        """Get the poll this vote belongs to"""
        return self.poll_option.poll


class CommunityNotification(SoftDeleteAuditableMixin):
    """
    Stores notifications when someone likes or comments on a post.
    """

    # Recipient of the notification (post author)
    recipient_profile_type = ForeignKey(
        ContentType, on_delete=CASCADE, related_name="recipient_notifications"
    )
    recipient_profile_id = PositiveIntegerField()
    recipient_profile = GenericForeignKey(
        "recipient_profile_type", "recipient_profile_id"
    )

    # Actor who performed the action (person who liked/commented)
    actor_profile_type = ForeignKey(
        ContentType, on_delete=CASCADE, related_name="actor_notifications"
    )
    actor_profile_id = PositiveIntegerField()
    actor_profile = GenericForeignKey("actor_profile_type", "actor_profile_id")

    notification_type = CharField(max_length=20, choices=NotificationTypes.choices)

    # The post that was liked/commented on
    post = ForeignKey(Post, on_delete=CASCADE, related_name="notifications")

    # for comment notifications
    comment = ForeignKey(
        Comment, on_delete=CASCADE, null=True, blank=True, related_name="notifications"
    )

    is_read = BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return f"{self.get_notification_type_display()} - Post {self.post.id}"


class Mention(SoftDeleteAuditableMixin):
    """
    Model to track user mentions in community content (Posts, Comments)
    """

    content_type = ForeignKey(ContentType, on_delete=CASCADE)
    content_id = PositiveIntegerField()
    content_object = GenericForeignKey("content_type", "content_id")

    # The user who was tagged/mentioned - using Participant model
    mentioned_participant = ForeignKey(
        ProfileParticipant,
        on_delete=CASCADE,
        related_name="mentions",
    )

    def __str__(self):
        return f"Mention of {self.mentioned_participant} in {self.content_object}"
