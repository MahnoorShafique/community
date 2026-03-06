from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import NotificationViewSet, PostViewSet, UserSearchViewSet

app_name = "community"
router = DefaultRouter()
router.register(r"posts", PostViewSet, basename="posts")
router.register(r"notifications", NotificationViewSet, basename="notifications")

urlpatterns = [
    path("", include(router.urls)),
    path(
        "search/users/", UserSearchViewSet.as_view({"get": "list"}), name="user-search"
    ),
]
