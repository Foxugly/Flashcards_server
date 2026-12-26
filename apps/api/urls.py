from django.urls import path

from apps.api.views import (
    admin_users,
    cards,
    changelog,
    collections,
    decors,
    illustrations,
    references,
    transfers,
    translate,
)
from apps.api.views import settings_views as sv

C = "collections/<slug:slug>/"
CARD = C + "cards/<str:code>/"

urlpatterns = [
    path("collections/", collections.CollectionListView.as_view()),
    path("transfers/incoming/", transfers.IncomingTransfersView.as_view()),
    path("admin/users/", admin_users.AccountListView.as_view()),
    path("admin/users/<int:user_id>/", admin_users.AccountDetailView.as_view()),
    path(C, collections.CollectionDetailView.as_view()),
    path(C + "image-plan/", collections.CollectionImagePlanView.as_view()),
    path(C + "decors/", decors.DecorListView.as_view()),
    path(C + "decors/preview/", decors.DecorPreviewView.as_view()),
    path(C + "decors/<int:decor_id>/", decors.DecorDetailView.as_view()),
    path(C + "decors/<int:decor_id>/base/", decors.DecorBaseView.as_view()),
    path(C + "decors/<int:decor_id>/generate/", decors.DecorGenerateView.as_view()),
    path(
        C + "decors/<int:decor_id>/images/<int:image_id>/",
        decors.DecorImageItemView.as_view(),
    ),
    path(
        C + "decors/<int:decor_id>/images/<int:image_id>/validate/",
        decors.DecorValidateView.as_view(),
    ),
    path(C + "members/", sv.MemberListView.as_view()),
    path(C + "members/<int:member_id>/", sv.MemberDetailView.as_view()),
    path(C + "categories/", sv.CategoryListView.as_view()),
    path(C + "categories/translate/", sv.CategoryTranslateView.as_view()),
    path(C + "categories/<int:category_id>/", sv.CategoryDetailView.as_view()),
    path(C + "statuses/", sv.StatusListView.as_view()),
    path(C + "statuses/<slug:key>/", sv.StatusDetailView.as_view()),
    path(C + "transitions/", sv.TransitionListView.as_view()),
    path(C + "transitions/<int:transition_id>/", sv.TransitionDetailView.as_view()),
    path(C + "changelog/", changelog.CollectionChangeLogView.as_view()),
    path(C + "transfer/", transfers.TransferView.as_view()),
    path(C + "transfer/accept/", transfers.TransferAcceptView.as_view()),
    path(C + "transfer/decline/", transfers.TransferDeclineView.as_view()),
    path(C + "cards/", cards.CardListView.as_view()),
    path(C + "translate/", translate.TranslateView.as_view()),
    path(C + "documents/", references.DocumentListView.as_view()),
    path(C + "documents/<int:doc_id>/", references.DocumentDetailView.as_view()),
    path(C + "checks/", references.CheckListView.as_view()),
    path(CARD, cards.CardDetailView.as_view()),
    path(CARD + "transition/", cards.CardTransitionView.as_view()),
    path(CARD + "image/", cards.CardImageView.as_view()),
    path(CARD + "images/", illustrations.CardImageListView.as_view()),
    path(CARD + "images/generate/", illustrations.CardImageGenerateView.as_view()),
    path(CARD + "images/<int:image_id>/", illustrations.CardImageItemView.as_view()),
    path(
        CARD + "images/<int:image_id>/retouch/",
        illustrations.CardImageRetouchView.as_view(),
    ),
    path(CARD + "images/<int:image_id>/use/", illustrations.CardImageUseView.as_view()),
    path(CARD + "image-scene/adapt/", illustrations.SceneAdaptView.as_view()),
    path(CARD + "image-scene/check/", illustrations.SceneCheckView.as_view()),
    path(CARD + "archive/", cards.CardArchiveView.as_view()),
    path(CARD + "restore/", cards.CardRestoreView.as_view()),
    path(CARD + "clone/", cards.CardCloneView.as_view()),
    path(CARD + "changelog/", changelog.CardChangeLogView.as_view()),
]
