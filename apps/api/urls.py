from django.urls import path

from apps.api.views import cards, changelog, collections
from apps.api.views import settings_views as sv

C = "collections/<slug:slug>/"
CARD = C + "cards/<str:code>/"

urlpatterns = [
    path("collections/", collections.CollectionListView.as_view()),
    path(C, collections.CollectionDetailView.as_view()),
    path(C + "members/", sv.MemberListView.as_view()),
    path(C + "members/<int:member_id>/", sv.MemberDetailView.as_view()),
    path(C + "categories/", sv.CategoryListView.as_view()),
    path(C + "categories/<int:category_id>/", sv.CategoryDetailView.as_view()),
    path(C + "statuses/", sv.StatusListView.as_view()),
    path(C + "statuses/<slug:key>/", sv.StatusDetailView.as_view()),
    path(C + "transitions/", sv.TransitionListView.as_view()),
    path(C + "transitions/<int:transition_id>/", sv.TransitionDetailView.as_view()),
    path(C + "changelog/", changelog.CollectionChangeLogView.as_view()),
    path(C + "cards/", cards.CardListView.as_view()),
    path(CARD, cards.CardDetailView.as_view()),
    path(CARD + "transition/", cards.CardTransitionView.as_view()),
    path(CARD + "image/", cards.CardImageView.as_view()),
    path(CARD + "archive/", cards.CardArchiveView.as_view()),
    path(CARD + "restore/", cards.CardRestoreView.as_view()),
    path(CARD + "changelog/", changelog.CardChangeLogView.as_view()),
]
