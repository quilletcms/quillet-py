"""The Django app, `"quilletcms.django"` in `INSTALLED_APPS`, labelled `quilletcms`."""

from django.apps import AppConfig  # pyright: ignore[reportMissingTypeStubs]


class QuilletConfig(AppConfig):
    """Without it the app would take Django's default label, `django`."""

    name = "quilletcms.django"
    label = "quilletcms"
