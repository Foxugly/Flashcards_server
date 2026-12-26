"""Members, categories, statuses, transitions (owner writes, member reads)."""

from __future__ import annotations

from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.api.serializers import (
    CategoryInSerializer,
    CategoryOutSerializer,
    EmailInSerializer,
    MemberOutSerializer,
    StatusInSerializer,
    StatusOutSerializer,
    TransitionInSerializer,
    TransitionOutSerializer,
)
from apps.api.views.base import CollectionView
from apps.collections_app import services
from apps.collections_app.models import CardStatus, Category, StatusTransition


class MemberListView(CollectionView):
    owner_writes = True

    @extend_schema(
        operation_id="members_list", responses=MemberOutSerializer(many=True)
    )
    def get(self, request: Request, slug: str) -> Response:
        qs = self.collection.members.select_related("user").order_by(
            "role", "user__email"
        )
        qs = sorted(qs, key=lambda m: (m.role != "owner", m.user.email))
        return Response(MemberOutSerializer(qs, many=True).data)

    @extend_schema(
        operation_id="members_create",
        request=EmailInSerializer,
        responses={201: MemberOutSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        s = EmailInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        member = services.add_member(
            self.collection, request.user, s.validated_data["email"]
        )
        return Response(
            MemberOutSerializer(member).data, status=status.HTTP_201_CREATED
        )


class MemberDetailView(CollectionView):
    owner_writes = True

    @extend_schema(operation_id="members_destroy", responses={204: None})
    def delete(self, request: Request, slug: str, member_id: int) -> Response:
        services.remove_member(self.collection, request.user, member_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _categories(collection):  # noqa: ANN001, ANN202
    return collection.categories.prefetch_related("translations")


class CategoryListView(CollectionView):
    owner_writes = True

    @extend_schema(
        operation_id="categories_list", responses=CategoryOutSerializer(many=True)
    )
    def get(self, request: Request, slug: str) -> Response:
        return Response(
            CategoryOutSerializer(_categories(self.collection), many=True).data
        )

    @extend_schema(
        operation_id="categories_create",
        request=CategoryInSerializer,
        responses={201: CategoryOutSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        s = CategoryInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        category = services.create_category(
            self.collection,
            request.user,
            translations=s.validated_data.get("translations", {}),
            sort_order=s.validated_data.get("sort_order", 0),
        )
        fresh = _categories(self.collection).get(pk=category.pk)
        return Response(
            CategoryOutSerializer(fresh).data, status=status.HTTP_201_CREATED
        )


class CategoryTranslateView(CollectionView):
    owner_writes = True
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai_translate"

    @extend_schema(
        operation_id="categories_translate",
        request=None,
        responses=CategoryOutSerializer(many=True),
        description="Claude translates and saves the names that are missing, from the "
        "reference language. A name already written is never replaced.",
    )
    def post(self, request: Request, slug: str) -> Response:
        services.translate_categories(self.collection, request.user)
        return Response(
            CategoryOutSerializer(_categories(self.collection), many=True).data
        )


class CategoryDetailView(CollectionView):
    owner_writes = True

    def _get(self, category_id: int) -> Category:
        category = _categories(self.collection).filter(pk=category_id).first()
        if category is None:
            raise NotFound()
        return category

    @extend_schema(
        operation_id="categories_update",
        request=CategoryInSerializer,
        responses=CategoryOutSerializer,
    )
    def patch(self, request: Request, slug: str, category_id: int) -> Response:
        s = CategoryInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.update_category(
            self._get(category_id), request.user, data=s.validated_data
        )
        return Response(CategoryOutSerializer(self._get(category_id)).data)

    @extend_schema(operation_id="categories_destroy", responses={204: None})
    def delete(self, request: Request, slug: str, category_id: int) -> Response:
        services.delete_category(self._get(category_id), request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _statuses(collection):  # noqa: ANN001, ANN202
    return collection.statuses.prefetch_related("translations")


class StatusListView(CollectionView):
    owner_writes = True

    @extend_schema(
        operation_id="statuses_list", responses=StatusOutSerializer(many=True)
    )
    def get(self, request: Request, slug: str) -> Response:
        return Response(StatusOutSerializer(_statuses(self.collection), many=True).data)

    @extend_schema(
        operation_id="statuses_create",
        request=StatusInSerializer,
        responses={201: StatusOutSerializer},
    )
    @transaction.atomic  # create + set initial: all or nothing
    def post(self, request: Request, slug: str) -> Response:
        s = StatusInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = dict(s.validated_data)
        make_initial = data.pop("is_initial", False)
        st = services.create_status(
            self.collection,
            request.user,
            key=data.get("key", ""),
            translations=data.get("translations", {}),
            **{
                k: data[k]
                for k in ("sort_order", "color", "allows_active")
                if k in data
            },
        )
        if make_initial:
            services.set_initial_status(self.collection, request.user, st.key)
        fresh = _statuses(self.collection).get(pk=st.pk)
        return Response(StatusOutSerializer(fresh).data, status=status.HTTP_201_CREATED)


class StatusDetailView(CollectionView):
    owner_writes = True

    def _get(self, key: str) -> CardStatus:
        st = _statuses(self.collection).filter(key=key).first()
        if st is None:
            raise NotFound()
        return st

    @extend_schema(
        operation_id="statuses_update",
        request=StatusInSerializer,
        responses=StatusOutSerializer,
    )
    @transaction.atomic  # initial flag + other fields: all or nothing
    def patch(self, request: Request, slug: str, key: str) -> Response:
        s = StatusInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = dict(s.validated_data)
        data.pop("key", None)  # keys are stable identifiers
        if data.pop("is_initial", False):
            services.set_initial_status(self.collection, request.user, key)
        if data:
            services.update_status(self._get(key), request.user, data=data)
        return Response(StatusOutSerializer(self._get(key)).data)

    @extend_schema(operation_id="statuses_destroy", responses={204: None})
    def delete(self, request: Request, slug: str, key: str) -> Response:
        services.delete_status(self._get(key), request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _transitions(collection):  # noqa: ANN001, ANN202
    return collection.transitions.select_related(
        "from_status", "to_status"
    ).prefetch_related("translations")


class TransitionListView(CollectionView):
    owner_writes = True

    @extend_schema(
        operation_id="transitions_list", responses=TransitionOutSerializer(many=True)
    )
    def get(self, request: Request, slug: str) -> Response:
        return Response(
            TransitionOutSerializer(_transitions(self.collection), many=True).data
        )

    @extend_schema(
        operation_id="transitions_create",
        request=TransitionInSerializer,
        responses={201: TransitionOutSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        s = TransitionInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = s.validated_data
        t = services.create_transition(
            self.collection,
            request.user,
            from_key=data.get("from", ""),
            to_key=data.get("to", ""),
            allowed_roles=data.get("allowed_roles", StatusTransition.OWNER_MODERATOR),
            translations=data.get("translations", {}),
        )
        fresh = _transitions(self.collection).get(pk=t.pk)
        return Response(
            TransitionOutSerializer(fresh).data, status=status.HTTP_201_CREATED
        )


class TransitionDetailView(CollectionView):
    owner_writes = True

    def _get(self, transition_id: int) -> StatusTransition:
        t = _transitions(self.collection).filter(pk=transition_id).first()
        if t is None:
            raise NotFound()
        return t

    @extend_schema(
        operation_id="transitions_update",
        request=TransitionInSerializer,
        responses=TransitionOutSerializer,
    )
    def patch(self, request: Request, slug: str, transition_id: int) -> Response:
        s = TransitionInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = {
            k: v
            for k, v in s.validated_data.items()
            if k in ("allowed_roles", "translations")
        }
        services.update_transition(self._get(transition_id), request.user, data=data)
        return Response(TransitionOutSerializer(self._get(transition_id)).data)

    @extend_schema(operation_id="transitions_destroy", responses={204: None})
    def delete(self, request: Request, slug: str, transition_id: int) -> Response:
        services.delete_transition(self._get(transition_id), request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)
