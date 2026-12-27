from django.utils import timezone
import datetime
from rest_framework.permissions import IsAdminUser
from django.shortcuts import render
import re
from urllib.parse import unquote
from typing import Optional
from datetime import date
from .models import Auction, Product, Comment, PageStats
from math import ceil
from .serializers import AuctionSerializer, ProductSerializer, CommentSerializer, ReplySerializer, RatingSerializer, SeriesSerializer, GetProductSerializer
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework import filters
from rest_framework import generics
from rest_framework import status
from rest_framework.authtoken.models import Token
from django.contrib.auth import authenticate
from rest_framework.pagination import PageNumberPagination
from django.db.models import Avg, Count
from django.conf import settings
from rest_framework.permissions import IsAuthenticated
from .serializers import EmiSerializer
from shop.models import Brand, Series, Category


def decode_slug(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    decoded = unquote(str(value))
    decoded = decoded.replace('-', ' ')
    decoded = re.sub(r"\s+", " ", decoded).strip()
    return decoded or None


def slug_key(value) -> str:
    """Same rules as the frontend's toSlug (utils/slugify.js), so "Headphone (a)" -> "headphone-a"."""
    value = re.sub(r"['’]", "", str(value).strip().lower())
    return re.sub(r"[^a-z0-9]+", "-", value).strip("-")


def ids_for_slug(model, raw):
    """Ids of the rows whose name slugifies to the URL segment. Names can hold brackets, dots or
    hyphens ("Headphone (a)", "HOCO.", "TP-Link") that the slug drops, so an exact-name match can't work."""
    key = slug_key(unquote(str(raw)))
    return [pk for pk, name in model.objects.values_list('pk', 'name') if slug_key(name) == key]

# @api_view(['GET'])
# def getProduct(request):
#     prods = Product.objects.all()
#     serializer = ProductSerializer(prods, many=True)
#     return Response(serializer.data)                  
#function based view ma image ko right path janna only relative path like / media/shop/images bata janxa so class based use grya

class CustomPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100
    
    def get_paginated_response(self, data):
        return Response({
            'links': {
                'next': self.get_next_link(),
                'previous': self.get_previous_link()
            },
            'count': self.page.paginator.count,
            'total_pages': self.page.paginator.num_pages,
            'current_page': self.page.number,
            'results': data
        })


class GetProduct(APIView):
    def get(self, request, format=None):
        # Retrieve query parameters for filtering
        min_rating = request.query_params.get('min_rating')
        min_price = request.query_params.get('min_price')
        max_price = request.query_params.get('max_price')
        # Instead of a single 'ordering' value, expect multiple ordering parameters
        ordering_fields = request.query_params.getlist('ordering')
        brand = request.query_params.get('brand')
        # Base queryset annotated with average rating and rating count
        queryset = Product.objects.visible().annotate(
            rating=Avg('ratings__rating'),
            ratings_count=Count('ratings')
        ).order_by('-published_date')
        
        # Apply filtering based on min_rating, min_price, and max_price if provided
        if min_rating:
            try:
                queryset = queryset.filter(rating__gte=float(min_rating))
            except (ValueError, TypeError):
                pass
        if min_price:
            try:
                queryset = queryset.filter(price__gte=float(min_price))
            except (ValueError, TypeError):
                pass
        if max_price:
            try:
                queryset = queryset.filter(price__lte=float(max_price))
            except (ValueError, TypeError):
                pass
        if brand:
            try:
                queryset = queryset.filter(brand__name__icontains=brand)
            except (ValueError, TypeError,):
                pass
        # Apply ordering based on multiple parameters
        if ordering_fields:
            # If there's only one ordering field and it contains spaces, split it into parts.
            if len(ordering_fields) == 1 and " " in ordering_fields[0]:
                ordering_fields = ordering_fields[0].split()
            queryset = queryset.order_by(*ordering_fields)
        
        # Paginate the queryset using the custom pagination class
        paginator = CustomPagination()
        paginated_queryset = paginator.paginate_queryset(queryset, request, view=self)
        serializer = ProductSerializer(paginated_queryset, many=True, context={'request': request})
        
        # Return a paginated response
        return paginator.get_paginated_response(serializer.data)



class GetDealProduct(APIView):

    def get(self, request, format=None):
        # Retrieve query parameters for filtering
        min_rating = request.query_params.get('min_rating')
        min_price = request.query_params.get('min_price')
        max_price = request.query_params.get('max_price')
        # Instead of a single 'ordering' value, expect multiple ordering parameters
        ordering_fields = request.query_params.getlist('ordering')
        brand = request.query_params.get('brand')
        # Base queryset annotated with average rating and rating count
        # Use select_related for ForeignKey relations and prefetch_related for reverse relations
        queryset = Product.objects.visible().filter(deal=True).select_related(
            'brand', 'category', 'sub_category', 'series'
        ).prefetch_related(
            'ratings', 'colors'
        ).annotate(
            rating=Avg('ratings__rating'),
            ratings_count=Count('ratings'),
        )
        
        # Apply filtering based on min_rating, min_price, and max_price if provided
        if min_rating:
            try:
                queryset = queryset.filter(rating__gte=float(min_rating))
            except (ValueError, TypeError):
                pass
        if min_price:
            try:
                queryset = queryset.filter(price__gte=float(min_price))
            except (ValueError, TypeError):
                pass
        if max_price:
            try:
                queryset = queryset.filter(price__lte=float(max_price))
            except (ValueError, TypeError):
                pass
        if brand:
            try:
                queryset = queryset.filter(brand__name__icontains=brand)
            except (ValueError, TypeError,):
                pass
        # Apply ordering based on multiple parameters
        if ordering_fields:
            # If there's only one ordering field and it contains spaces, split it into parts.
            if len(ordering_fields) == 1 and " " in ordering_fields[0]:
                ordering_fields = ordering_fields[0].split()
            queryset = queryset.order_by(*ordering_fields)
        
        # Paginate the queryset using the custom pagination class
        paginator = CustomPagination()
        paginated_queryset = paginator.paginate_queryset(queryset, request, view=self)
        serializer = ProductSerializer(paginated_queryset, many=True, context={'request': request})
        
        # Return a paginated response
        return paginator.get_paginated_response(serializer.data)



class ApiSearch(generics.ListAPIView):
    serializer_class = GetProductSerializer 
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['product_id','name', 'description','brand__name','category__name','sub_category__name','series__name']
    ordering_fields = ['price']  # Add more ordering fields if needed
    pagination_class = CustomPagination

    def get_queryset(self):
        # Base queryset annotated with average rating and ratings count
        # Use select_related for ForeignKey relations and prefetch_related for reverse relations
        queryset = Product.objects.visible().select_related(
            'brand', 'category', 'sub_category', 'series'
        ).prefetch_related(
            'ratings', 'colors'
        ).annotate(
            rating=Avg('ratings__rating'),
            ratings_count=Count('ratings')
        )   
        
        request = self.request
        # Retrieve query parameters for filtering
        min_rating = request.query_params.get('min_rating')
        min_price = request.query_params.get('min_price')
        max_price = request.query_params.get('max_price')
        brand = request.query_params.get('brand')
        ordering_fields = request.query_params.getlist('ordering')
        
        # Filter by minimum rating
        if min_rating:
            try:
                queryset = queryset.filter(rating__gte=float(min_rating))
            except (ValueError, TypeError):
                pass

        # Filter by minimum and maximum price
        if min_price:
            try:
                queryset = queryset.filter(price__gte=float(min_price))
            except (ValueError, TypeError):
                pass
        if max_price:
            try:
                queryset = queryset.filter(price__lte=float(max_price))
            except (ValueError, TypeError):
                pass

        # Filter by brand (case-insensitive partial match)
        if brand:
            try:
                queryset = queryset.filter(brand__name__icontains=brand)
            except (ValueError, TypeError):
                pass

        # Apply ordering if provided. If a single ordering parameter contains spaces,
        # split it into multiple fields.
        if ordering_fields:
            if len(ordering_fields) == 1 and " " in ordering_fields[0]:
                ordering_fields = ordering_fields[0].split()
            queryset = queryset.order_by(*ordering_fields)
        
        return queryset


class BrandSearch(generics.ListAPIView):
    queryset = Product.objects.visible()
    serializer_class = ProductSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['brandName']
    ordering_fields = ['price']

class ProductSearch(APIView):
    
    def get(self,request,id):
        try:
            product = Product.objects.visible().get(pk=id)
        except Product.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)
        serializer = ProductSerializer(product,context={"request": request})
        return Response(serializer.data)


        

class CatSearch(generics.ListAPIView):
    serializer_class = ProductSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    ordering_fields = ['price', 'min_rating','rating','min_price','max_price']
    pagination_class = CustomPagination

    def get_queryset(self):
        cat = self.kwargs.get('name')
        brand = decode_slug(self.kwargs.get('brandname'))
        series = decode_slug(self.kwargs.get('series')) or decode_slug(self.kwargs.get('seriesname'))

        min_rating = self.request.query_params.get('min_rating')
        min_price = self.request.query_params.get('min_price')
        max_price = self.request.query_params.get('max_price')

        queryset = Product.objects.visible().filter(category_id__in=ids_for_slug(Category, cat)).select_related(
            'brand', 'category', 'sub_category', 'series'
        ).prefetch_related(
            'ratings', 'colors'
        )
        if brand:
            queryset = queryset.filter(brand_id__in=ids_for_slug(Brand, brand))
        if series:
            queryset = queryset.filter(series_id__in=ids_for_slug(Series, series))
        queryset = queryset.annotate(
            rating=Avg('ratings__rating'),
            ratings_count=Count('ratings')
        )

        if min_rating:
            try:
                min_rating = float(min_rating)
                queryset = queryset.filter(rating__gte=min_rating)
            except (ValueError, TypeError):
                pass
        
        if min_price:
            try:
                min_price = float(min_price)
                queryset = queryset.filter(price__gte=min_price)
            except (ValueError, TypeError):
                pass
        if max_price:
            try:
                max_price = float(max_price)
                queryset = queryset.filter(price__lte=max_price)
            except (ValueError, TypeError):
                pass
        
        queryset = queryset.order_by('-published_date')

        return queryset

    
class SubcatSearch(generics.ListAPIView):
    serializer_class = ProductSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    ordering_fields = ['price', 'min_rating','rating','min_price','max_price']
    pagination_class = CustomPagination
    
    def get_queryset(self):
        sub_cat = self.kwargs.get('name')
        min_rating = self.request.query_params.get('min_rating')
        min_price = self.request.query_params.get('min_price')
        max_price = self.request.query_params.get('max_price')
        
        queryset = Product.objects.visible().filter(sub_category__iexact=sub_cat)

        queryset = queryset.annotate(
            rating=Avg('ratings__rating'),
            ratings_count=Count('ratings')
        )
        
        # Filter by minimum rating if provided
        if min_rating:
            try:
                min_rating = float(min_rating)
                queryset = queryset.filter(rating__gte=min_rating)
            except (ValueError, TypeError):
                pass
        
        if min_price:
            try:
                min_price = float(min_price)
                queryset = queryset.filter(price__gte=min_price)
            except (ValueError, TypeError):
                pass
        if max_price:
            try:
                max_price = float(max_price)
                queryset = queryset.filter(price__lte=max_price)
            except (ValueError, TypeError):
                pass

        return queryset
    
class CatBrandSearch(generics.ListAPIView):
    serializer_class = ProductSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    ordering_fields = ['price', 'min_rating','rating','min_price','max_price']
    pagination_class = CustomPagination

    def get_queryset(self):
        cat = self.kwargs.get('catname')
        brand = decode_slug(self.kwargs.get('brandname'))


        min_rating = self.request.query_params.get('min_rating')
        min_price = self.request.query_params.get('min_price')
        max_price = self.request.query_params.get('max_price')

        queryset = Product.objects.visible().filter(category_id__in=ids_for_slug(Category, cat))
        if brand:
            queryset = queryset.filter(brand_id__in=ids_for_slug(Brand, brand))
        queryset = queryset.annotate(
            rating=Avg('ratings__rating'),
            ratings_count=Count('ratings')
        )

        if min_rating:
            try:
                min_rating = float(min_rating)
                queryset = queryset.filter(rating__gte=min_rating)
            except (ValueError, TypeError):
                pass
        
        if min_price:
            try:
                min_price = float(min_price)
                queryset = queryset.filter(price__gte=min_price)
            except (ValueError, TypeError):
                pass
        if max_price:
            try:
                max_price = float(max_price)
                queryset = queryset.filter(price__lte=max_price)
            except (ValueError, TypeError):
                pass

        queryset = queryset.order_by('-published_date')

        return queryset
    
class SeriesSearch(generics.ListAPIView):
    serializer_class = ProductSerializer
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    ordering_fields = ['price']

    def get_queryset(self):
        cat = decode_slug(self.kwargs.get('catname'))
        brand = decode_slug(self.kwargs.get('brandname'))
        series = decode_slug(self.kwargs.get('seriesname'))

        if not (cat and brand and series):
            return Product.objects.none()

        return Product.objects.visible().filter(
            category_id__in=ids_for_slug(Category, cat),
            brand_id__in=ids_for_slug(Brand, brand),
            series_id__in=ids_for_slug(Series, series),
        )

class CommentView(APIView):
    def post(self, request, product_id):
        data = request.data
        product = Product.objects.get(pk=product_id)
        user = request.user  # Get the user making the request
        serializer = CommentSerializer(data=data, context={'request': request})
        if serializer.is_valid():
            serializer.save(product=product, user = user)  
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ReplyView(APIView):
    def post(self, request, comment_id):
        data = request.data
        comment = Comment.objects.get(pk=comment_id)
        user = request.user  # Get the user making the request
        serializer = ReplySerializer(data=data, context={'request': request})
        if serializer.is_valid():
            serializer.save(comment=comment, user=user)  # Save the new comment
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class RatingView(APIView):
    def post(self,request,product_id):
        data = request.data
        user = request.user
        product = Product.objects.get(pk=product_id)
        serializer = RatingSerializer(data=data)
        if serializer.is_valid(raise_exception=True):
            serializer.save(user=user, product=product)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        
            

class NavSearchView(APIView):   
    def get(self,request):
        search = request.query_params.get('search')
        #now get 10 products that match the search
        products = Product.objects.visible().filter(name__icontains=search)[:10]
        list = []
        for p in products:
            list.append({"name":p.name,"id":p.product_id,"image":p.images.first().image.url, "price":p.price})
        return Response(list)

class NavCatView(APIView):
    def get(self,request):
        # search = request.query_params.get('search')
        #now get brands and series that match the search
        #filter the products that match the search and then get brands and series that match the search
        # products = Product.objects.filter(category__name__iexact=search)
        categories = Category.objects.all()
        list1 = []
        for category in categories:
            list = []
            brands = Brand.objects.filter(category=category)
            for b in brands:
                series = b.series.filter(category=category)
                series = SeriesSerializer(series,many=True).data
                list.append({"brand":b.name,"series":series})
            list1.append({category.name:list})
            
        return Response(list1)


class EmiView(APIView):
    # permission_classes = [IsAuthenticated]
    def post(self,request):
        data = request.data
        serializer = EmiSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data,status=status.HTTP_201_CREATED)
        return Response(serializer.errors,status=status.HTTP_400_BAD_REQUEST)   



class TaggedProductsView(APIView):
    def get(self,request):
        tag = request.query_params.get('tag')
        if tag == 'trending':
            products = Product.objects.visible().filter(trending=True)
        elif tag == 'best_seller':
            products = Product.objects.visible().filter(best_seller=True)
        elif tag == 'latest':
            products = Product.objects.visible().order_by('-published_date')[:12]
        serializer = ProductSerializer(products,many=True,context={'request': request})
        return Response(serializer.data)


class RecommendationsView(APIView):
    # Complementary category mappings for cross-sells
    COMPLEMENTARY_CATEGORIES = {
        'laptop': ['mouse', 'keyboard', 'monitor', 'headphone', 'laptop bag', 'cooling pad'],
        'smartphone': ['earphone', 'headphone', 'powerbank', 'mobile case', 'screen protector'],
        'desktop': ['mouse', 'keyboard', 'monitor', 'speaker', 'webcam'],
        'camera': ['memory card', 'camera bag', 'tripod', 'lens'],
        'gaming': ['mouse', 'keyboard', 'headphone', 'gaming chair', 'controller'],
        'tablet': ['stylus', 'tablet case', 'screen protector', 'keyboard'],
    }
    
    def get(self, request):
        product_id = request.query_params.get('product_id')
        
        if not product_id:
            return Response({'error': 'product_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            current_product = Product.objects.visible().get(product_id=product_id)
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=status.HTTP_404_NOT_FOUND)
        
        recommendations = {
            'upsells': [],
            'complementary': [],
            'trending': []
        }
        
        # Get category name for complementary products
        category_name = current_product.category.name.lower() if current_product.category else ''
        
        # 1. UPSELLING: Same category, 10-50% higher price, prioritize hot/trending
        if current_product.category:
            min_price = current_product.price * 1.1  # 10% higher
            max_price = current_product.price * 1.5  # 50% higher
            
            upsell_candidates = Product.objects.visible().filter(
                category=current_product.category,
                price__gte=min_price,
                price__lte=max_price,
                stock__gt=0
            ).exclude(
                product_id=product_id
            )
            
            # Calculate priority score: hot=4, trending=3, featured=2, new=1
            upsells = []
            for product in upsell_candidates:
                score = 0
                if hasattr(product, 'hot') and product.hot:
                    score += 4
                if product.trending:
                    score += 3
                if product.featured:
                    score += 2
                if product.deal:
                    score += 1
                upsells.append((product, score))
            
            # Sort by priority score and take top 15
            upsells.sort(key=lambda x: x[1], reverse=True)
            recommendations['upsells'] = ProductSerializer(
                [p[0] for p in upsells[:15]], 
                many=True, 
                context={'request': request}
            ).data
        
        # 2. COMPLEMENTARY PRODUCTS: Cross-category recommendations
        complementary_cats = []
        for key, values in self.COMPLEMENTARY_CATEGORIES.items():
            if key in category_name:
                complementary_cats = values
                break
        
        if complementary_cats:
            # Get categories that match complementary names
            matching_categories = Category.objects.filter(
                name__iregex=r'(' + '|'.join(complementary_cats) + ')'
            )
            
            if matching_categories.exists():
                complementary_products = Product.objects.visible().filter(
                    category__in=matching_categories,
                    stock__gt=0
                ).exclude(
                    product_id=product_id
                )
                
                # Calculate priority scores
                comps = []
                for product in complementary_products:
                    score = 0
                    if hasattr(product, 'hot') and product.hot:
                        score += 4
                    if product.trending:
                        score += 3
                    if product.featured:
                        score += 2
                    if product.deal:
                        score += 1
                    comps.append((product, score))
                
                # Sort by priority and take top 15
                comps.sort(key=lambda x: x[1], reverse=True)
                print(comps)
                recommendations['complementary'] = ProductSerializer(
                    [p[0] for p in comps[:15]], 
                    many=True, 
                    context={'request': request}
                ).data
        
        # 3. FALLBACK: Trending/Hot products if not enough recommendations
        total_recs = len(recommendations['upsells']) + len(recommendations['complementary'])
        if total_recs < 10:
            needed = 15 - total_recs
            trending_products = Product.objects.visible().filter(
                stock__gt=0
            ).filter(
                trending=True
            ).exclude(
                product_id=product_id
            ).order_by('-published_date')[:needed]
            
            recommendations['trending'] = ProductSerializer(
                trending_products, 
                many=True, 
                context={'request': request}
            ).data
        
        return Response(recommendations)
class VisitView(APIView):
    def get(self, request):
        stats, created = PageStats.objects.get_or_create(pk=1)
        # Reset visits if it's a new day
        if stats.last_reset != date.today():
            stats.visits = 0
            stats.last_reset = date.today()
            stats.save()
        return Response({'visits': stats.visits})

    def post(self, request):
        stats, created = PageStats.objects.get_or_create(pk=1)
        # Reset visits if it's a new day
        if stats.last_reset != date.today():
            stats.visits = 0
            stats.last_reset = date.today()
        stats.visits += 1
        stats.save()
        return Response({'visits': stats.visits})

RECENT_AUCTIONS = datetime.timedelta(hours=24)


def _auctions_on_show(now):
    """Auctions the auction page shows: upcoming and live ones, and those sold or ended in the last day."""
    from django.db.models import Q
    recent = now - RECENT_AUCTIONS
    return (Auction.objects.filter(
        Q(status=Auction.ACTIVE, ends_at__isnull=True) | Q(status=Auction.ACTIVE, ends_at__gt=recent)
        | Q(status=Auction.SOLD, sold_at__gt=recent)).order_by('starts_at'))


class AuctionListView(APIView):
    """GET /shop/api/auction/: the auctions on show, with the server's clock so the page can run each price itself."""
    authentication_classes = []

    def get(self, request):
        now = timezone.now()
        auctions = _auctions_on_show(now).select_related('product').prefetch_related('product__images')[:50]
        data = AuctionSerializer(auctions, many=True, context={'request': request, 'now': now}).data
        return Response({'server_now': now, 'results': data}, headers={'Cache-Control': 'no-store'})


class AuctionStatusView(APIView):
    """GET /shop/api/auction/status/: just which auctions are on show and their state, for the page to poll cheaply.
    The price needs no polling: it follows from the clock."""
    authentication_classes = []

    def get(self, request):
        now = timezone.now()
        auctions = _auctions_on_show(now)[:50]
        return Response({
            'server_now': now,
            'auctions': [{'id': a.id, 'state': a.state(now), 'sold_at': a.sold_at, 'sold_price': a.sold_price}
                         for a in auctions],
        }, headers={'Cache-Control': 'no-store'})

class BulkAttributeUpdateView(APIView):
    permission_classes = [IsAdminUser]  # replaces a product's specs: staff only
    """
    Update multiple product attributes at once.
    
    POST /api/product-attributes/bulk-update/{product_id}/
    
    Expected JSON format:
    {
        "attributes": [
            {"attribute": "CPU", "value": "Intel i5-12th Gen"},
            {"attribute": "RAM", "value": "8GB DDR4"},
            {"attribute": "Storage", "value": "512GB SSD"}
        ]
    }
    """
    def post(self, request, product_id):
        try:
            product = Product.objects.get(product_id=product_id)
        except Product.DoesNotExist:
            return Response(
                {'error': f'Product with ID {product_id} not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        attributes_data = request.data.get('attributes', [])
        
        if not attributes_data:
            return Response(
                {'error': 'No attributes provided'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            # Delete existing attributes
            from shop.models import ProductAttribute
            ProductAttribute.objects.filter(product=product).delete()
            
            # Create new attributes
            created_count = 0
            for attr_data in attributes_data:
                attr_name = attr_data.get('attribute', '').strip()
                attr_value = attr_data.get('value', '').strip()
                
                if attr_name and attr_value:
                    ProductAttribute.objects.create(
                        product=product,
                        attribute=attr_name,
                        value=attr_value
                    )
                    created_count += 1
            
            return Response({
                'success': True,
                'message': f'Successfully updated {created_count} attributes for product {product_id}',
                'product_id': product_id,
                'attributes_updated': created_count
            }, status=status.HTTP_200_OK)
        
        except Exception as e:
            return Response(
                {'error': f'Error updating attributes: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
