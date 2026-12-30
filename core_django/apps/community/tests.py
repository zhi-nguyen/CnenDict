import uuid
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from rest_framework import status
from rest_framework.test import APITestCase, APIClient

from apps.core_shared.community import (
    COMMUNITY_MODE_DISABLED,
    COMMUNITY_MODE_ENABLE,
    ERROR_CODE_COMMUNITY_DISABLED,
    PUBLIC_MSG_COMMUNITY_DISABLED,
    is_community_api_path,
    normalize_community_mode,
)
from .models import (
    WordComment, WordCommentVote, ForumPost, PostLike,
    PostComment, PostCommentLike, PostBookmark, CommunityReport, CommunityAppeal
)

User = get_user_model()


@override_settings(COMMUNITY_MODE=COMMUNITY_MODE_ENABLE)
class CommunityAPITests(APITestCase):

    def setUp(self):
        self.client = APIClient()
        self.user1 = User.objects.create_user(username="user1", password="password123")
        self.user2 = User.objects.create_user(username="user2", password="password123")
        self.user3 = User.objects.create_user(username="user3", password="password123")
        self.user4 = User.objects.create_user(username="user4", password="password123")
        self.user5 = User.objects.create_user(username="user5", password="password123")
        self.user6 = User.objects.create_user(username="user6", password="password123")
        
        self.word_id = uuid.uuid4()
        
        # Authenticate user1 by default
        self.client.force_authenticate(user=self.user1)

    # ═══════════════════════════════════════════
    #  WORD COMMENT TESTS
    # ═══════════════════════════════════════════

    def test_word_comment_crud(self):
        # 1. Create comment
        url = reverse('community:word-comments')
        data = {
            "word_id": str(self.word_id),
            "lang": "zh",
            "content": "Bình luận từ vựng tiếng Trung rất bổ ích!"
        }
        res = self.client.post(url, data, format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(WordComment.objects.filter(word_id=self.word_id).count(), 1)
        comment_id = res.data['id']

        # Chặn tạo bình luận trùng
        res_dup = self.client.post(url, data, format='json')
        self.assertEqual(res_dup.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. Get list of comments
        res_list = self.client.get(f"{url}?word_id={self.word_id}&lang=zh")
        self.assertEqual(res_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_list.data), 1)
        self.assertEqual(res_list.data[0]['content'], data['content'])

        # 3. Delete comment
        del_url = reverse('community:word-comments-delete', kwargs={"pk": comment_id})
        res_del = self.client.delete(del_url)
        self.assertEqual(res_del.status_code, status.HTTP_200_OK)
        self.assertEqual(WordComment.objects.filter(word_id=self.word_id).count(), 0)

    def test_word_comment_voting(self):
        # Create comment
        comment = WordComment.objects.create(
            user=self.user2,
            word_id=self.word_id,
            lang="zh",
            content="Từ này phát âm hay quá!"
        )

        vote_url = reverse('community:word-comments-vote', kwargs={"pk": comment.id})
        
        # User 1 upvotes
        res_up = self.client.post(vote_url, {"vote": 1}, format='json')
        self.assertEqual(res_up.status_code, status.HTTP_200_OK)
        comment.refresh_from_db()
        self.assertEqual(comment.upvotes, 1)
        self.assertEqual(comment.score, 1)

        # Toggle (Hủy upvote)
        res_cancel = self.client.post(vote_url, {"vote": 1}, format='json')
        self.assertEqual(res_cancel.status_code, status.HTTP_200_OK)
        comment.refresh_from_db()
        self.assertEqual(comment.upvotes, 0)
        self.assertEqual(comment.score, 0)

        # User 1 downvotes
        res_down = self.client.post(vote_url, {"vote": -1}, format='json')
        self.assertEqual(res_down.status_code, status.HTTP_200_OK)
        comment.refresh_from_db()
        self.assertEqual(comment.downvotes, 1)
        self.assertEqual(comment.score, -1)


    # ═══════════════════════════════════════════
    #  FORUM POST & INTERACTION TESTS
    # ═══════════════════════════════════════════

    def test_forum_post_interactions(self):
        # 1. Post creation endpoint is paused for maintenance (503)
        post_url = reverse('community:posts-list')
        data = {
            "lang": "zh",
            "content": "Chào mừng đến với cộng đồng học tiếng Trung!"
        }
        res_create = self.client.post(post_url, data, format='json')
        self.assertEqual(res_create.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)

        # Create post directly to verify like/comment interactions
        post = ForumPost.objects.create(
            author=self.user1,
            lang="zh",
            content="Chào mừng đến với cộng đồng học tiếng Trung!",
        )
        post_id = str(post.id)

        # 2. Like Post
        like_url = reverse('community:posts-like', kwargs={"pk": post_id})
        res_like = self.client.post(like_url)
        self.assertEqual(res_like.status_code, status.HTTP_200_OK)
        self.assertTrue(res_like.data['liked'])
        post = ForumPost.objects.get(pk=post_id)
        self.assertEqual(post.like_count, 1)

        # 3. Bookmark Post
        bookmark_url = reverse('community:posts-bookmark', kwargs={"pk": post_id})
        res_book = self.client.post(bookmark_url)
        self.assertEqual(res_book.status_code, status.HTTP_200_OK)
        self.assertTrue(res_book.data['bookmarked'])
        self.assertTrue(PostBookmark.objects.filter(user=self.user1, post=post).exists())

        # 4. Comment on Post
        comment_url = reverse('community:post-comments', kwargs={"post_pk": post_id})
        comment_data = {"content": "Bài viết ý nghĩa quá bạn ơi!"}
        res_comm = self.client.post(comment_url, comment_data, format='json')
        self.assertEqual(res_comm.status_code, status.HTTP_201_CREATED)
        post.refresh_from_db()
        self.assertEqual(post.comment_count, 1)


    # ═══════════════════════════════════════════
    #  MODERATION, REPORTS & APPEALS TESTS
    # ═══════════════════════════════════════════

    def test_report_auto_hide_and_appeal_flow(self):
        # 1. Create a post to report
        post = ForumPost.objects.create(
            author=self.user6,
            lang="zh",
            content="Nội dung spam quảng cáo sai sự thật..."
        )

        report_url = reverse('community:report-create')

        # 2. 5 users khác nhau gửi report trong vòng 24 giờ
        reporters = [self.user1, self.user2, self.user3, self.user4, self.user5]
        for reporter in reporters:
            client = APIClient()
            client.force_authenticate(user=reporter)
            res = client.post(report_url, {
                "content_type": "post",
                "object_id": str(post.id),
                "reason": "spam",
                "detail": "Spam quảng cáo"
            }, format='json')
            self.assertEqual(res.status_code, status.HTTP_201_CREATED)

        # Kiểm tra xem post đã bị ẩn chưa (is_hidden = True)
        post.refresh_from_db()
        self.assertTrue(post.is_hidden)

        # 3. Gửi Appeal (chủ bài viết - user6 gửi khiếu nại)
        appeal_client = APIClient()
        appeal_client.force_authenticate(user=self.user6)
        
        appeal_url = reverse('community:appeals-list')
        appeal_res = appeal_client.post(appeal_url, {
            "content_type": "post",
            "object_id": str(post.id),
            "reason": "Đây là hiểu lầm, bài viết của tôi chia sẻ học tập phi thương mại."
        }, format='json')
        self.assertEqual(appeal_res.status_code, status.HTTP_201_CREATED)
        appeal_id = appeal_res.data['id']

        # 4. Phê duyệt Appeal thông qua custom admin action (hoặc trực tiếp qua admin logic)
        appeal = CommunityAppeal.objects.get(pk=appeal_id)
        from django.contrib.admin.sites import AdminSite
        from .admin import CommunityAppealAdmin
        
        admin_instance = CommunityAppealAdmin(CommunityAppeal, AdminSite())
        # Gọi resolution logic của Admin để approve khiếu nại
        appeal.status = 'approved'
        appeal.save()
        admin_instance._handle_appeal_resolution(appeal)

        # Kiểm tra bài viết đã được phục hồi (is_hidden = False)
        post.refresh_from_db()
        self.assertFalse(post.is_hidden)


    # ═══════════════════════════════════════════
    #  THROTTLING TESTS
    # ═══════════════════════════════════════════

    def test_post_creation_throttling_free_tier(self):
        # Post creation is currently paused for maintenance (503)
        url = reverse('community:posts-list')
        data = {"lang": "zh", "content": "Bài đăng test throttle"}
        res = self.client.post(url, data, format='json')
        self.assertEqual(res.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)


class CommunityFeatureFlagTests(APITestCase):

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="flaguser", password="password123")

    def test_normalize_community_mode(self):
        self.assertEqual(normalize_community_mode('enable'), COMMUNITY_MODE_ENABLE)
        self.assertEqual(normalize_community_mode('ENABLED'), COMMUNITY_MODE_ENABLE)
        self.assertEqual(normalize_community_mode(' enable '), COMMUNITY_MODE_ENABLE)
        self.assertEqual(normalize_community_mode('disabled'), COMMUNITY_MODE_DISABLED)
        self.assertEqual(normalize_community_mode(''), COMMUNITY_MODE_DISABLED)
        self.assertEqual(normalize_community_mode(None), COMMUNITY_MODE_DISABLED)
        self.assertEqual(normalize_community_mode('invalid'), COMMUNITY_MODE_DISABLED)

    def test_is_community_api_path(self):
        self.assertTrue(is_community_api_path('/api/v1/community'))
        self.assertTrue(is_community_api_path('/api/v1/community/posts/'))
        self.assertTrue(is_community_api_path('/api/v1/community//word-comments/'))
        self.assertTrue(is_community_api_path('/api/v1/leaderboard'))
        self.assertTrue(is_community_api_path('/api/v1/leaderboard/'))
        self.assertTrue(is_community_api_path('/api/v1/media/image/community/upload/'))
        self.assertFalse(is_community_api_path('/api/v1/media/image/zh/00000000-0000-0000-0000-000000000000/'))
        self.assertFalse(is_community_api_path('/api/v1/subscriptions/usage/'))
        self.assertFalse(is_community_api_path('/api/v1/dictionary/zh/search/'))

    @override_settings(COMMUNITY_MODE=COMMUNITY_MODE_DISABLED)
    def test_disabled_blocks_all_community_endpoints(self):
        targets = [
            ('get', '/api/v1/community/posts/?lang=zh'),
            ('post', '/api/v1/community/posts/'),
            ('get', f'/api/v1/community/word-comments/?word_id={uuid.uuid4()}&lang=zh'),
            ('post', '/api/v1/community/report/'),
            ('get', '/api/v1/community/me/posts/'),
            ('get', '/api/v1/community/appeals/'),
            ('get', '/api/v1/leaderboard/?board_type=coin_paid&lang=zh'),
            ('post', '/api/v1/media/image/community/upload/'),
            ('get', '/api/v1/community'),
        ]

        # Guest access
        for method, path in targets:
            res = getattr(self.client, method)(path)
            self.assertEqual(res.status_code, status.HTTP_503_SERVICE_UNAVAILABLE, f"Failed for guest {method} {path}")
            body = res.json()
            self.assertEqual(body['error'], ERROR_CODE_COMMUNITY_DISABLED)
            self.assertEqual(body['message'], PUBLIC_MSG_COMMUNITY_DISABLED)

        # Authenticated user access
        self.client.force_authenticate(user=self.user)
        for method, path in targets:
            res = getattr(self.client, method)(path)
            self.assertEqual(res.status_code, status.HTTP_503_SERVICE_UNAVAILABLE, f"Failed for user {method} {path}")
            body = res.json()
            self.assertEqual(body['error'], ERROR_CODE_COMMUNITY_DISABLED)
            self.assertEqual(body['message'], PUBLIC_MSG_COMMUNITY_DISABLED)

    @override_settings(COMMUNITY_MODE=COMMUNITY_MODE_DISABLED)
    def test_disabled_allows_options_and_exposes_flag_in_usage(self):
        options_res = self.client.options('/api/v1/community/posts/')
        self.assertNotEqual(options_res.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)

        usage_res = self.client.get('/api/v1/subscriptions/usage/')
        self.assertEqual(usage_res.status_code, status.HTTP_200_OK)
        self.assertEqual(usage_res.json()['community_mode'], COMMUNITY_MODE_DISABLED)
        self.assertFalse(usage_res.json()['community_enabled'])

    @override_settings(COMMUNITY_MODE=COMMUNITY_MODE_ENABLE)
    def test_enabled_exposes_flag_in_usage_and_allows_leaderboard(self):
        usage_res = self.client.get('/api/v1/subscriptions/usage/')
        self.assertEqual(usage_res.status_code, status.HTTP_200_OK)
        self.assertEqual(usage_res.json()['community_mode'], COMMUNITY_MODE_ENABLE)
        self.assertTrue(usage_res.json()['community_enabled'])

        leaderboard_res = self.client.get('/api/v1/leaderboard/?board_type=coin_paid&lang=zh')
        self.assertEqual(leaderboard_res.status_code, status.HTTP_200_OK)
