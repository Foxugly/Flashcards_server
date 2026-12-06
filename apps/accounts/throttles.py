from rest_framework.throttling import AnonRateThrottle


class RegisterRateThrottle(AnonRateThrottle):
    scope = "register"


class EmailRateThrottle(AnonRateThrottle):
    """Endpoints that send a mail or check a key (resend, reset, confirm)."""

    scope = "email"
