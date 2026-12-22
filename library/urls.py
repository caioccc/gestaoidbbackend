from django.urls import path
from rest_framework.routers import DefaultRouter

from . import viewsets

router = DefaultRouter()
router.register('shelves', viewsets.ShelfViewSet, basename='library-shelf')
router.register('books', viewsets.BookViewSet, basename='library-book')
router.register('loans', viewsets.BookLoanViewSet, basename='library-loan')

urlpatterns = [
    path(
        'public-link/',
        viewsets.LibraryPublicLinkView.as_view(),
        name='library-public-link',
    ),
    path(
        'public/catalog/<str:hash>/',
        viewsets.PublicCatalogView.as_view(),
        name='library-public-catalog',
    ),
] + router.urls
