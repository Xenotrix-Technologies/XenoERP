from .settings import *  # noqa

MIGRATION_MODULES = {app.split('.')[-1]: None for app in INSTALLED_APPS}
