from django.urls import path

from apps.accounts import views

urlpatterns = [
    path("register/", views.RegisterView.as_view(), name="auth-register"),
    path("me/deactivate/", views.DeactivateView.as_view(), name="auth-deactivate"),
    path("confirm/", views.ConfirmEmailView.as_view(), name="auth-confirm"),
    path("resend/", views.ResendConfirmationView.as_view(), name="auth-resend"),
    path(
        "password/reset/", views.PasswordResetView.as_view(), name="auth-password-reset"
    ),
    path(
        "password/reset/confirm/",
        views.PasswordResetConfirmView.as_view(),
        name="auth-password-reset-confirm",
    ),
]
