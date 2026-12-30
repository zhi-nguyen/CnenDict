from typing import Callable

from django.http import HttpRequest, HttpResponse

from apps.core_shared.community import (
    build_community_disabled_json_response,
    is_community_api_path,
    is_community_enabled,
)


class CommunityFeatureFlagMiddleware:
    """Block community, leaderboard, and community upload APIs before auth/DB work when disabled."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if (
            request.method != "OPTIONS"
            and not is_community_enabled()
            and is_community_api_path(request.path)
        ):
            return build_community_disabled_json_response()
        return self.get_response(request)
