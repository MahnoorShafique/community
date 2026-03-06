import json
import logging
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django_tenants.utils import schema_context
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.tokens import AccessToken

from taleemabad_core.apps.community.utils import get_user_profile_by_type_and_id

User = get_user_model()
logger = logging.getLogger(__name__)


class NotificationConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        query_params = parse_qs(self.scope["query_string"].decode())
        token = query_params.get("token", [None])[0]
        self.profile_type = query_params.get("profile_type", [None])[0]
        self.profile_id = query_params.get("profile_id", [None])[0]

        # Get tenant from scope (set by middleware)
        self.tenant = self.scope.get("tenant")
        if not self.tenant:
            logger.error("No tenant found in scope - middleware may not be working")
            await self.close()
            return

        logger.info(f"WebSocket connecting with tenant: {self.tenant.schema_name}")

        # Validate required parameters
        if not self.profile_type or not self.profile_id:
            logger.info("Missing profile_type or profile_id in connection parameters")
            await self.close()
            return

        # Try to authenticate with JWT token if provided
        self.user = self.scope.get("user", AnonymousUser())
        if token and isinstance(self.user, AnonymousUser):
            logger.info("Attempting JWT authentication for WebSocket connection")
            self.user = await self.get_user_from_jwt(token)

        # Check if user is authenticated
        if not self.user or not self.user.is_authenticated:
            logger.warning(
                f"WebSocket connection rejected: User not authenticated. Profile: {self.profile_type}_{self.profile_id}"
            )
            await self.close()
            return

        try:
            # Verify user has access to this profile
            await self.get_user_profile()
            self.group_name = f"notifications_{self.profile_type}_{self.profile_id}"
            await self.channel_layer.group_add(self.group_name, self.channel_name)
            await self.accept()
            logger.info(
                f"WebSocket connection established for user {self.user.id}, group: {self.group_name}"
            )
        except Exception as e:
            logger.error(
                f"WebSocket connection failed for user {self.user.id} in tenant {self.tenant.schema_name}: {str(e)}"
            )
            await self.close()

    async def disconnect(self, close_code):
        if hasattr(self, "group_name"):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
            logger.info(
                f"WebSocket disconnected from group: {self.group_name}, close_code: {close_code}"
            )

    async def notification_message(self, event):
        await self.send(
            text_data=json.dumps({"type": "notification", "data": event["data"]})
        )

    @database_sync_to_async
    def get_user_from_jwt(self, token_string):
        """Authenticate user from JWT token"""
        try:
            # Validate and decode the JWT token
            token = AccessToken(token_string)
            user_id = token.payload.get("user_id")
            if user_id:
                # Use tenant context to ensure we query the correct schema
                with schema_context(self.tenant.schema_name):
                    user = User.objects.get(id=user_id)
                    logger.info(
                        f"JWT authentication successful for user_id: {user_id} in tenant: {self.tenant.schema_name}"
                    )
                    return user
        except (InvalidToken, TokenError) as e:
            logger.warning(f"Invalid JWT token provided: {str(e)}")
        except User.DoesNotExist:
            logger.warning(
                f"User not found: user_id={user_id} in tenant: {self.tenant.schema_name}"
            )
        except Exception as e:
            logger.error(
                f"Unexpected error during JWT authentication in tenant {self.tenant.schema_name}: {str(e)}"
            )
        return AnonymousUser()

    @database_sync_to_async
    def get_user_profile(self):
        """Get user profile within tenant context"""
        with schema_context(self.tenant.schema_name):
            return get_user_profile_by_type_and_id(
                self.user, self.profile_type, self.profile_id
            )
