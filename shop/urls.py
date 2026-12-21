from django.contrib import admin
from django.urls import path
from . import views, admin_api, admin_bundles, bundles
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)



urlpatterns = [
    path('api/admin/bundles/', admin_bundles.BundleListView.as_view(), name='admin-bundles'),
    path('api/admin/bundles/<int:pk>/', admin_bundles.BundleDetailView.as_view(), name='admin-bundle'),
    # Bundles (before api/<slug:id>/ so "bundles" isn't read as a product id)
    path('api/bundles/', bundles.BundleListView.as_view(), name='bundles'),
    path('api/bundles/quote/', bundles.BundleQuoteView.as_view(), name='bundle-quote'),
    path('api/bundles/<slug:slug>/', bundles.BundleDetailView.as_view(), name='bundle'),
    # Staff catalogue (before api/<slug:id>/ so these paths aren't read as product ids)
    path('api/admin/products/', admin_api.ProductListView.as_view(), name='admin-products'),
    path('api/admin/products/options/', admin_api.ProductOptionsView.as_view(), name='admin-product-options'),
    path('api/admin/products/bulk/', admin_api.ProductBulkView.as_view(), name='admin-products-bulk'),
    path('api/admin/products/<str:pk>/', admin_api.ProductDetailView.as_view(), name='admin-product'),
    path('api/admin/products/<str:pk>/duplicate/', admin_api.ProductDuplicateView.as_view(), name='admin-product-duplicate'),
    path('api/admin/products/<str:pk>/images/', admin_api.ProductImagesView.as_view(), name='admin-product-images'),
    path('api/admin/products/<str:pk>/images/<int:image_id>/', admin_api.ProductImageDeleteView.as_view(), name='admin-product-image'),
    path('api/', views.GetProduct.as_view(), name='api'),
    path('api/tagged/', views.TaggedProductsView.as_view(), name='tagged_products'),
    path('api/recommendations/', views.RecommendationsView.as_view(), name='recommendations'),
    path('api/deals/', views.GetDealProduct.as_view(), name='api'),
    path('api/navsearch/', views.NavSearchView.as_view(), name='search'),
    path('api/navcat/', views.NavCatView.as_view(), name='navcat'),
    path('api/search/', views.ApiSearch.as_view(), name='search'),
    path('api/visits/', views.VisitView.as_view(), name='visits'),
    path('api/auction/', views.AuctionListView.as_view(), name='auction'),
    path('api/auction/status/', views.AuctionStatusView.as_view(), name='auction-status'),
    path('api/<slug:id>/', views.ProductSearch.as_view(), name='about_product'),
    path('api/catsearch/<str:name>/', views.CatSearch.as_view(), name='catsearch'),
    path('api/catsearch/<str:catname>/brand/<str:brandname>/', views.CatBrandSearch.as_view(), name='catbrandsearch'),
    path('api/catsearch/<str:name>/<str:brandname>/<str:series>/', views.CatSearch.as_view(), name='catsearch'),
    path('api/subcatsearch/<str:name>/', views.SubcatSearch.as_view(), name='subcatsearch'),
    path('api/comments/<str:product_id>/', views.CommentView.as_view(), name='comment'),
    path('api/replies/<int:comment_id>/', views.ReplyView.as_view(), name='comment'),
    path('api/brandsearch',views.BrandSearch.as_view(),name='brandsearch'),
    path('api/catsearch/<str:catname>/<str:brandname>/<str:seriesname>',views.SeriesSearch.as_view(), name='seriessearch'),
    path('api/token/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('api/rating/<str:product_id>/',views.RatingView.as_view(), name="rating"),
    path('api/emi/',views.EmiView.as_view(), name="emi"),
    path('api/product-attributes/bulk-update/<int:product_id>/', views.BulkAttributeUpdateView.as_view(), name='bulk_update_attributes'),
]
