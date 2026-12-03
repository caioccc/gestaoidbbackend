from rest_framework.routers import DefaultRouter

from . import viewsets

router = DefaultRouter()
router.register('assets', viewsets.MediaAssetViewSet, basename='media-asset')

urlpatterns = router.urls
