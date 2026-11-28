from django.urls import path

from catalog.views import price

urlpatterns = [path("price/<int:cents>/", price)]
