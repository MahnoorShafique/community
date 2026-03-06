from django.db.models import TextChoices


class ProfileType(TextChoices):
    """Profile types for the community app"""

    TEACHER = "teacherprofile", "Teacher Profile"
    PRINCIPAL = "principalprofile", "Principal Profile"
    COACH = "coachprofile", "Coach Profile"
    AREA_EDUCATION_OFFICER = (
        "areaeducationofficerprofile",
        "Area Education Officer Profile",
    )


class NotificationTypes(TextChoices):
    """Notification types for community interactions"""

    LIKE = "like", "Post Liked"
    COMMENT = "comment", "Post Commented"
    POLL_VOTE = "poll_vote", "Poll Voted"
    MENTION = "mention", "Mentioned"
