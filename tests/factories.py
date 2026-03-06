from django.contrib.contenttypes.models import ContentType
from factory import Faker, LazyAttribute, SubFactory
from factory.django import DjangoModelFactory

from taleemabad_core.apps.community.models import Comment, Like, Poll, PollOption, Post
from taleemabad_core.apps.users.models import TeacherProfile
from taleemabad_core.apps.users.tests.factories import TeacherProfileFactory


class PostFactory(DjangoModelFactory):
    title = Faker("sentence", nb_words=5)
    content = Faker("text")
    author_profile_type = LazyAttribute(
        lambda o: ContentType.objects.get_for_model(TeacherProfile)
    )
    author_profile_id = LazyAttribute(lambda o: TeacherProfileFactory().pk)

    class Meta:
        model = Post


class CommentFactory(DjangoModelFactory):
    post = SubFactory(PostFactory)
    content = Faker("text")
    author_profile_type = LazyAttribute(
        lambda o: ContentType.objects.get_for_model(TeacherProfile)
    )
    author_profile_id = LazyAttribute(lambda o: TeacherProfileFactory().pk)

    class Meta:
        model = Comment


class PollFactory(DjangoModelFactory):
    question = Faker("sentence")

    class Meta:
        model = Poll


class PollOptionFactory(DjangoModelFactory):
    poll = SubFactory(PollFactory)
    text = Faker("word")
    order = 1

    class Meta:
        model = PollOption


class LikeFactory(DjangoModelFactory):
    post = SubFactory(PostFactory)
    profile_type = LazyAttribute(
        lambda o: ContentType.objects.get_for_model(TeacherProfile)
    )
    profile_id = LazyAttribute(lambda o: TeacherProfileFactory().pk)

    class Meta:
        model = Like
