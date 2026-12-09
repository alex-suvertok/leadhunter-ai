"""Development settings for LeadHunter AI."""

from .base import *  # noqa: F403

DEBUG = True

# Allow common local hosts by default in development.
if not ALLOWED_HOSTS:  # noqa: F405
    ALLOWED_HOSTS = ["localhost", "127.0.0.1", "0.0.0.0"]  # noqa: F405

# Make API browsable in local development for convenience.
REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = [  # noqa: F405
    "rest_framework.renderers.JSONRenderer",
    "rest_framework.renderers.BrowsableAPIRenderer",
]
