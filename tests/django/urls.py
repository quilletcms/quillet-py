"""The test site's URLs: the default asset view, which tests replace through `route`."""

from django.urls import path

from quilletcms.django import asset_view

urlpatterns = [path("media/<str:asset_id>", asset_view())]
