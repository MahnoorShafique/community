"""
WebSocket middleware for django-tenants integration
"""
import logging

from asgiref.sync import sync_to_async
from django.db import connection

from taleemabad_core.apps.tenants.models import Domain, Tenant

logger = logging.getLogger(__name__)


class TenantWebSocketMiddleware:
    """
    WebSocket middleware to resolve tenant from Host header and set tenant context
    """

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        logger.info(f"TenantWebSocketMiddleware called for scope type: {scope['type']}")
        if scope["type"] == "websocket":
            # Get hostname from headers
            headers = dict(scope.get("headers", []))
            host = headers.get(b"host", b"").decode()

            # Strip port from hostname (e.g., localhost:8000 -> localhost)
            hostname = host.split(":")[0] if ":" in host else host

            logger.info(f"WebSocket connecting to host: {host}, hostname: {hostname}")

            try:
                # Resolve tenant from hostname using async database call
                tenant = await self._get_tenant_by_domain(hostname)
                if tenant:
                    logger.info(
                        f"Resolved tenant: {tenant.schema_name} for hostname: {hostname}"
                    )

                    # Set tenant context
                    connection.set_tenant(tenant)
                    scope["tenant"] = tenant
                else:
                    raise Exception("Tenant not found")

            except Exception as e:
                logger.error(f"Failed to resolve tenant for hostname {hostname}: {e}")
                # Fallback to public schema
                try:
                    public_tenant = await self._get_public_tenant()
                    if public_tenant:
                        connection.set_tenant(public_tenant)
                        scope["tenant"] = public_tenant
                        logger.info("Using public tenant as fallback")
                except Exception as fallback_error:
                    logger.error(f"Failed to get public tenant: {fallback_error}")

        return await self.inner(scope, receive, send)

    @sync_to_async
    def _get_tenant_by_domain(self, hostname):
        """Async wrapper to get tenant by domain"""
        try:
            domain = Domain.objects.get(domain=hostname)
            return domain.tenant
        except Domain.DoesNotExist:
            return None
        except Exception as e:
            logger.error(f"Error getting tenant by domain: {e}")
            return None

    @sync_to_async
    def _get_public_tenant(self):
        """Async wrapper to get public tenant"""
        try:
            return Tenant.objects.get(schema_name="public")
        except Exception as e:
            logger.error(f"Error getting public tenant: {e}")
            return None
