import logging
from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from taleemabad_core.apps.community.api.pagination import CommunityPostPagination
from taleemabad_core.apps.community.models import (
    Comment,
    CommunityNotification,
    Like,
    PollOption,
    PollVote,
    Post,
)
from taleemabad_core.apps.community.signals import poll_votes_bulk_created
from taleemabad_core.apps.community.utils import (
    get_unread_notification_count,
    get_user_profile_by_type_and_id,
    mark_notifications_as_read,
)
from taleemabad_core.apps.community.websocket_utils import (
    send_realtime_unread_count_update,
)
from taleemabad_core.apps.users.models import User

from .serializers import (
    CommentSerializer,
    CommunityNotificationSerializer,
    LikeSerializer,
    PollSerializer,
    PostSerializer,
    UserSearchSerializer,
)

logger = logging.getLogger(__name__)


class PostViewSet(ModelViewSet):
    """
    ViewSet for community posts.
    """

    queryset = Post.objects.filter(is_active=True).order_by("-created")
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    serializer_class = PostSerializer
    pagination_class = CommunityPostPagination

    @action(detail=False, methods=["GET"], url_path="my-feed")
    def my_feed(self, request):
        """Get all posts created by the current user's profile (My Feed)"""
        user = request.user

        profile_type = request.query_params.get("profile_type")
        profile_id = request.query_params.get("profile_id")

        try:
            active_profile = get_user_profile_by_type_and_id(
                user, profile_type, profile_id
            )
        except ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

        content_type = ContentType.objects.get_for_model(active_profile.__class__)

        user_posts = self.queryset.filter(
            author_profile_type=content_type,
            author_profile_id=active_profile.id,
            is_active=True,
        ).order_by("-created")

        page = self.paginate_queryset(user_posts)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(user_posts, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=["DELETE"], url_path="soft-delete")
    def soft_delete_post(self, request, pk=None):
        """Soft delete a post (only post author can do this)"""
        post = self.get_object()
        user = request.user

        # Get profile_type and profile_id from request data or query params
        profile_type = request.data.get("profile_type") or request.query_params.get(
            "profile_type"
        )
        profile_id = request.data.get("profile_id") or request.query_params.get(
            "profile_id"
        )

        # Get user's profile using the utility function (handles all validation)
        try:
            active_profile = get_user_profile_by_type_and_id(
                user, profile_type, profile_id
            )
        except ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

        # Check if user is the author
        author_type = ContentType.objects.get_for_model(active_profile.__class__)
        if (
            post.author_profile_type != author_type
            or post.author_profile_id != active_profile.id
        ):
            return Response(
                {"error": "Only the post author can delete the post"},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Perform soft deletion
        post.is_active = False
        post.save()

        return Response(
            {"message": "Post deleted successfully"}, status=status.HTTP_200_OK
        )

    @action(detail=True, methods=["GET", "POST", "DELETE"], url_path="likes")
    def likes(self, request, pk=None):
        """Handle all like operations for a post"""
        post = self.get_object()

        # Handle GET - Get all likes for a post
        if request.method == "GET":
            likes = post.likes.all()
            serializer = LikeSerializer(likes, many=True, context={"request": request})
            return Response(serializer.data)

        user = request.user

        # For POST and DELETE, get profile_type and profile_id from request data
        profile_type = request.data.get("profile_type")
        profile_id = request.data.get("profile_id")

        # Get user's profile using the utility function (handles all validation)
        try:
            active_profile = get_user_profile_by_type_and_id(
                user, profile_type, profile_id
            )
        except ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

        # Get content type for the active profile
        content_type = ContentType.objects.get_for_model(active_profile.__class__)

        # Handle POST - Create like
        if request.method == "POST":
            try:
                like, created = Like.objects.get_or_create(
                    post=post, profile_type=content_type, profile_id=active_profile.id
                )

                if created:
                    return Response(
                        {"status": "liked", "likes_count": post.likes.count()},
                        status=status.HTTP_201_CREATED,
                    )
                else:
                    return Response(
                        {"error": "Post already liked"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            except Exception as e:
                return Response(
                    {"error": f"An error occurred while liking the post: {str(e)}"},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

        # Handle DELETE - Remove like
        elif request.method == "DELETE":
            # Find and delete the like
            like = Like.objects.filter(
                post=post, profile_type=content_type, profile_id=active_profile.id
            ).first()

            if not like:
                return Response(
                    {"error": "Post not liked yet"}, status=status.HTTP_400_BAD_REQUEST
                )

            like.delete()

            return Response(
                {"status": "unliked", "likes_count": post.likes.count()},
                status=status.HTTP_200_OK,
            )

    @action(detail=True, methods=["GET", "POST", "PUT", "DELETE"], url_path="comments")
    def comments(self, request, pk=None):
        """Handle comment operations for a post"""
        post = self.get_object()

        # Get all comments for a post
        if request.method == "GET":
            comments = post.comments.filter(is_active=True).order_by("created")
            serializer = CommentSerializer(
                comments, many=True, context={"request": request}
            )
            return Response(serializer.data)

        # Create a new comment
        elif request.method == "POST":
            user = request.user

            # Get profile_type and profile_id from request data
            profile_type = request.data.get("profile_type")
            profile_id = request.data.get("profile_id")

            try:
                active_profile = get_user_profile_by_type_and_id(
                    user, profile_type, profile_id
                )
            except ValidationError as e:
                return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

            # Create comment data
            comment_data = request.data.copy()
            comment_data["post"] = post.id

            serializer = CommentSerializer(
                data=comment_data, context={"request": request}
            )

            if serializer.is_valid():
                comment = serializer.save()
                return Response(
                    {
                        "comment": CommentSerializer(
                            comment, context={"request": request}
                        ).data,
                        "comments_count": post.comments.filter(is_active=True).count(),
                    },
                    status=status.HTTP_201_CREATED,
                )

            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # Update comment content
        elif request.method == "PUT":
            user = request.user
            comment_id = request.data.get("comment_id")
            profile_type = request.data.get("profile_type")
            profile_id = request.data.get("profile_id")

            if not comment_id:
                return Response(
                    {"error": "comment_id is required for updating"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                # Get the comment and ensure it belongs to this post
                comment = post.comments.get(id=comment_id, is_active=True)
            except Comment.DoesNotExist:
                return Response(
                    {"error": "Comment not found on this post"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            # Get user's profile by type and ID using generic helper
            try:
                active_profile = get_user_profile_by_type_and_id(
                    user, profile_type, profile_id
                )
            except ValidationError as e:
                return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

            # Check if user owns the comment
            content_type = ContentType.objects.get_for_model(active_profile.__class__)
            if (
                comment.author_profile_type != content_type
                or comment.author_profile_id != active_profile.id
            ):
                return Response(
                    {"error": "You can only update your own comments"},
                    status=status.HTTP_403_FORBIDDEN,
                )

            serializer = CommentSerializer(
                comment, data=request.data, partial=True, context={"request": request}
            )

            if serializer.is_valid():
                updated_comment = serializer.save()
                return Response(
                    CommentSerializer(
                        updated_comment, context={"request": request}
                    ).data,
                    status=status.HTTP_200_OK,
                )

            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # Soft delete a comment
        elif request.method == "DELETE":
            user = request.user
            comment_id = request.data.get("comment_id")
            profile_type = request.data.get("profile_type")
            profile_id = request.data.get("profile_id")

            if not comment_id:
                return Response(
                    {"error": "comment_id is required for deletion"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                # Get the comment and ensure it belongs to this post
                comment = post.comments.get(id=comment_id, is_active=True)
            except Comment.DoesNotExist:
                return Response(
                    {"error": "Comment not found on this post"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            # Get user's profile by type and ID using generic helper
            try:
                active_profile = get_user_profile_by_type_and_id(
                    user, profile_type, profile_id
                )
            except ValidationError as e:
                return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

            # Check if user owns the comment
            content_type = ContentType.objects.get_for_model(active_profile.__class__)
            if (
                comment.author_profile_type != content_type
                or comment.author_profile_id != active_profile.id
            ):
                return Response(
                    {"error": "You can only delete your own comments"},
                    status=status.HTTP_403_FORBIDDEN,
                )

            # Perform soft deletion
            comment.is_active = False
            comment.save()

            return Response(
                {
                    "message": "Comment deleted successfully",
                    "comments_count": post.comments.filter(is_active=True).count(),
                },
                status=status.HTTP_200_OK,
            )

    @action(detail=False, methods=["GET"], url_path="trending")
    def trending_posts(self, request):
        """Get trending posts based on highest likes, comments count, and poll votes"""

        days = int(request.query_params.get("days", 7))
        limit = int(request.query_params.get("limit", 200))

        date_threshold = timezone.now() - timedelta(days=days)

        # Query trending posts based on highest engagement (likes + comments + poll votes) in the last 'days' days
        trending_posts = (
            Post.objects.filter(is_active=True, created__gte=date_threshold)
            .annotate(
                total_likes=Count("likes", distinct=True),
                total_comments=Count(
                    "comments", filter=Q(comments__is_active=True), distinct=True
                ),
                total_poll_votes=Count("poll__options__votes", distinct=True),
                total_engagement=Count("likes", distinct=True)
                + Count("comments", filter=Q(comments__is_active=True), distinct=True)
                + Count("poll__options__votes", distinct=True),
            )
            .filter(total_engagement__gt=0)
            .order_by(
                "-total_engagement",
                "-total_likes",
                "-total_comments",
                "-total_poll_votes",
                "-created",
            )[:limit]
        )

        serializer = self.get_serializer(trending_posts, many=True)

        response_data = {
            "trending_posts": serializer.data,
            "period_days": days,
            "total_results": len(serializer.data),
        }

        return Response(response_data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="poll/vote")
    def vote_on_poll(self, request, pk=None):
        """Allow user to vote on a post's poll"""
        post = self.get_object()

        if not post.poll:
            return Response(
                {"error": "This post does not have a poll"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        poll = post.poll

        if not poll.is_open:
            return Response(
                {"error": "This poll is closed"}, status=status.HTTP_400_BAD_REQUEST
            )

        option_ids = request.data.get("option_ids", [])
        if not option_ids:
            return Response(
                {"error": "At least one option must be selected"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Validate multiple choice setting
        if not poll.is_multiple_choice and len(option_ids) > 1:
            return Response(
                {"error": "This poll allows only single choice"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Get profile_type and profile_id from request data
        user = request.user
        profile_type = request.data.get("profile_type")
        profile_id = request.data.get("profile_id")

        try:
            active_profile = get_user_profile_by_type_and_id(
                user, profile_type, profile_id
            )
        except ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

        valid_options = PollOption.objects.filter(
            id__in=option_ids, poll=poll
        ).values_list("id", flat=True)

        # Check if all provided option IDs are valid
        invalid_option_ids = set(option_ids) - set(valid_options)
        if invalid_option_ids:
            return Response(
                {"error": f"Invalid option IDs: {list(invalid_option_ids)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            voter_content_type = ContentType.objects.get_for_model(
                active_profile.__class__
            )

            # For single choice polls, delete existing votes first
            if not poll.is_multiple_choice:
                PollVote.objects.filter(
                    poll_option__poll=poll,
                    voter_profile_type=voter_content_type,
                    voter_profile_id=active_profile.id,
                ).delete()

            existing_votes = set(
                PollVote.objects.filter(
                    poll_option_id__in=option_ids,
                    voter_profile_type=voter_content_type,
                    voter_profile_id=active_profile.id,
                ).values_list("poll_option_id", flat=True)
            )

            new_votes = []
            for option_id in option_ids:
                if option_id not in existing_votes:
                    new_votes.append(
                        PollVote(
                            poll_option_id=option_id,
                            voter_profile_type=voter_content_type,
                            voter_profile_id=active_profile.id,
                        )
                    )

            # Bulk create all new votes at once
            if new_votes:
                PollVote.objects.bulk_create(new_votes)

                poll_votes_bulk_created.send(
                    sender=self.__class__,
                    post_id=post.id,
                    voter_profile_type=voter_content_type,
                    voter_profile_id=active_profile.id,
                )

        return Response(
            {
                "message": "Vote recorded successfully",
                "votes_created": len(new_votes),
                "total_options_voted": len(option_ids),
            }
        )

    @action(detail=True, methods=["get"], url_path="poll/results")
    def poll_results(self, request, pk=None):
        """Get poll results for a post"""
        post = self.get_object()

        if not post.poll:
            return Response(
                {"error": "This post does not have a poll"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        poll_serializer = PollSerializer(post.poll, context={"request": request})
        return Response(poll_serializer.data)

    @action(detail=True, methods=["patch"], url_path="poll/close")
    def close_poll(self, request, pk=None):
        """Close a poll (only post author can do this)"""
        post = self.get_object()

        if not post.poll:
            return Response(
                {"error": "This post does not have a poll"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Get profile_type and profile_id from request data or query params
        user = request.user
        profile_type = request.data.get("profile_type") or request.query_params.get(
            "profile_type"
        )
        profile_id = request.data.get("profile_id") or request.query_params.get(
            "profile_id"
        )

        try:
            active_profile = get_user_profile_by_type_and_id(
                user, profile_type, profile_id
            )
        except ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

        # Check if user is the author
        author_type = ContentType.objects.get_for_model(active_profile.__class__)
        if (
            post.author_profile_type != author_type
            or post.author_profile_id != active_profile.id
        ):
            return Response(
                {"error": "Only the post author can close the poll"},
                status=status.HTTP_403_FORBIDDEN,
            )

        poll = post.poll
        poll.closes_at = timezone.now()
        poll.save()

        return Response({"message": "Poll closed successfully"})


class NotificationViewSet(ModelViewSet):
    """ViewSet for handling user community notifications"""

    serializer_class = CommunityNotificationSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = CommunityPostPagination

    def get_queryset(self):
        """Get notifications for the user's profile"""
        profile_type = self.request.data.get(
            "profile_type"
        ) or self.request.query_params.get("profile_type")
        profile_id = self.request.data.get(
            "profile_id"
        ) or self.request.query_params.get("profile_id")

        profile = get_user_profile_by_type_and_id(
            self.request.user, profile_type, profile_id
        )
        content_type = ContentType.objects.get_for_model(profile.__class__)

        return (
            CommunityNotification.objects.filter(
                recipient_profile_type=content_type, recipient_profile_id=profile.id
            )
            .select_related("post", "comment")
            .order_by("-created")
        )

    @action(detail=False, methods=["get"])
    def unread_count(self, request):
        """Get count of unread notifications"""
        profile_type = request.query_params.get("profile_type")
        profile_id = request.query_params.get("profile_id")

        try:
            profile = get_user_profile_by_type_and_id(
                request.user, profile_type, profile_id
            )
            count = get_unread_notification_count(profile.__class__, profile.id)
            return Response({"unread_count": count})
        except ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=["post"])
    def mark_all_read(self, request):
        """Mark all notifications as read"""
        profile_type = request.data.get("profile_type") or request.query_params.get(
            "profile_type"
        )
        profile_id = request.data.get("profile_id") or request.query_params.get(
            "profile_id"
        )

        try:
            profile = get_user_profile_by_type_and_id(
                request.user, profile_type, profile_id
            )
            count = mark_notifications_as_read(profile.__class__, profile.id)
            # Send real-time unread count update
            try:
                send_realtime_unread_count_update(profile_type, profile_id)
            except Exception as ws_e:
                logger.error(
                    f"Error sending real-time unread count update: {str(ws_e)}"
                )

            return Response({"marked_read": count})
        except ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response(
                {"error": f"Profile error: {e!s}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(detail=True, methods=["patch"])
    def mark_read(self, request, pk=None):
        """Mark specific notification as read"""
        try:
            notification = self.get_object()

            if not notification.is_read:
                notification.is_read = True
                notification.save()

                # Send real-time unread count update
                try:
                    profile_type = notification.recipient_profile_type.model.lower()
                    profile_id = notification.recipient_profile_id
                    send_realtime_unread_count_update(profile_type, profile_id)
                except Exception as ws_e:
                    logger.error(
                        f"Error sending real-time unread count update: {str(ws_e)}"
                    )

            return Response({"status": "marked_read"})

        except Exception as e:
            return Response(
                {"error": f"Error: {e!s}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class UserSearchViewSet(ModelViewSet):
    """
    ViewSet for searching users based on name for tagging/mentioning.
    Returns random users if no query provided, filtered users if query exists.
    """

    serializer_class = UserSearchSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get"]

    def get_queryset(self):
        query = self.request.query_params.get("q", "")

        # Base queryset with users who have active profiles
        base_queryset = (
            User.objects.filter(
                Q(is_active=True)
                & (
                    Q(principalprofiles__is_active=True)
                    | Q(teacherprofiles__is_active=True)
                    | Q(areaeducationofficerprofiles__is_active=True)
                    | Q(coachprofiles__is_active=True)
                )
            )
            .prefetch_related(
                "principalprofiles__school__region",
                "teacherprofiles__school__region",
                "areaeducationofficerprofiles__school_group",
                "coachprofiles",
            )
            .distinct()
        )

        if query:
            return base_queryset.filter(name__icontains=query)[:20]
        else:
            return base_queryset.order_by("?")[:20]

    def list(self, request, *args, **kwargs):
        """Override list to add custom response format"""
        queryset = self.get_queryset()
        serializer = self.get_serializer(queryset, many=True)

        return Response(
            {"users": serializer.data, "count": len(serializer.data)},
            status=status.HTTP_200_OK,
        )
