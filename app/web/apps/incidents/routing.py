from django.urls import re_path

from apps.incidents.consumers import EventsConsumer

websocket_urlpatterns = [re_path(r"^ws/events/?$", EventsConsumer.as_asgi())]
