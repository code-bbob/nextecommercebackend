from rest_framework import serializers
from .models import Auction, Product, Comment, Repliess, ProductImage, Rating, Series,Emi, ProductAttribute, Color, Variant
from django.contrib.auth.models import User

class ReplySerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField() #yo garexi i can define serializers for user by myself i.e. user ko kun attribute pathaune vanera
    comment = serializers.PrimaryKeyRelatedField(read_only=True)
    user_dp = serializers.SerializerMethodField()
    class Meta:
        model = Repliess
        fields = ['user', 'comment','text','published_date','user_dp']
    def get_user(self, obj):
        return obj.user.name
    
    def get_user_dp(self, obj):
        request = self.context.get('request')
        if obj.user.dp and request:
            return request.build_absolute_uri(f"/media/{obj.user.dp}")



class CommentSerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField() #yo garexi i can define serializers for user by myself i.e. user ko kun attribute pathaune vanera
    product = serializers.PrimaryKeyRelatedField(read_only=True)
    replies = ReplySerializer(many=True, read_only=True)
    user_dp = serializers.SerializerMethodField()

    class Meta:
        model = Comment
        fields = '__all__'

    def get_user(self, obj):
        return obj.user.name
    
    def get_user_dp(self, obj):
        request = self.context.get('request')
        if obj.user.dp:
            return request.build_absolute_uri(f"/media/{obj.user.dp}")
    
class ProductImageSerializer(serializers.ModelSerializer):
    color_name = serializers.SerializerMethodField()
    hex = serializers.SerializerMethodField()
    class Meta:
        model = ProductImage
        fields = ['image','color','color_name','hex']

    def get_color_name(self, obj):
        return obj.color.name if obj.color else None

    def get_hex(self, obj):
        return obj.color.hex if obj.color else None

class RatingSerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField(read_only = True)
    product = serializers.PrimaryKeyRelatedField(read_only =True)
    image = serializers.SerializerMethodField()
    user_dp = serializers.SerializerMethodField(read_only = True)
    
    class Meta:
        model = Rating
        fields = '__all__'

    def get_user(self, obj):
        return obj.user.name
    
    def get_image(self, obj):
        request = self.context.get('request')
        if obj.image:
            return request.build_absolute_uri(obj.image.url)
        return None
    def get_user_dp(self, obj):
        request = self.context.get('request')
        if obj.user.dp:
            return request.build_absolute_uri(f"/media/{obj.user.dp}")
        
class ProductAttributeSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductAttribute
        fields = ['attribute', 'value']


class ColorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Color
        fields = ['id', 'name', 'hex']


class VariantSerializer(serializers.ModelSerializer):
    class Meta:
        model = Variant
        fields = ['id', 'name', 'additional_price']
    
class GetProductSerializer(serializers.ModelSerializer):
    # comments = CommentSerializer(many=True, read_only=True)
    images = ProductImageSerializer(many = True, read_only = True)
    # brandName = serializers.SerializerMethodField()
    ratings = serializers.SerializerMethodField()
    category = serializers.StringRelatedField()
    colors = ColorSerializer(many=True, read_only=True)
    variants = VariantSerializer(many=True, read_only=True)
    # sub_category = serializers.StringRelatedField()
    # attributes = ProductAttributeSerializer(many=True, read_only=True)
    class Meta:
        model = Product
        # fields = '__all__'
        fields = ['product_id','name','category','price','old_price', 'before_deal_price','in_stock','images','ratings', 'colors', 'variants']

    def get_ratings(self,obj):
        request = self.context.get('request')
        stats = {}
        ratings = Rating.objects.filter(product=obj)
        if ratings.exists():
            total_ratings = ratings.count()
            #show how many stars ratings were rated acc to each star
            rating_dict = {1:0, 2:0, 3:0, 4:0, 5:0}
            for rating in ratings:
                rating_dict[rating.rating] += 1
            avg_rating = sum(rating.rating for rating in ratings) / len(ratings)
            avg_rating = round(avg_rating, 1)
            stats = {'total_ratings': total_ratings, 'rating_dict': rating_dict, 'avg_rating': avg_rating}
        else:
            stats = {'total_ratings': 0, 'rating_dict': {1:0, 2:0, 3:0, 4:0, 5:0}, 'avg_rating':0}
        serializer = RatingSerializer(ratings, many=True, context={'request': request})
        return {"stats":stats, "data":serializer.data}
    
    def get_brandName(self, obj):
        return obj.brand.name


class ProductSerializer(serializers.ModelSerializer):
    comments = CommentSerializer(many=True, read_only=True)
    images = ProductImageSerializer(many = True, read_only = True)
    brandName = serializers.SerializerMethodField()
    seriesName = serializers.SerializerMethodField()
    ratings = serializers.SerializerMethodField()
    category = serializers.StringRelatedField()
    sub_category = serializers.StringRelatedField()
    attributes = ProductAttributeSerializer(many=True, read_only=True)
    colors = ColorSerializer(many=True, read_only=True)
    variants = VariantSerializer(many=True, read_only=True)
    class Meta:
        model = Product
        fields = '__all__'

    def get_ratings(self,obj):
        request = self.context.get('request')
        stats = {}
        ratings = Rating.objects.filter(product=obj)
        if ratings.exists():
            total_ratings = ratings.count()
            #show how many stars ratings were rated acc to each star
            rating_dict = {1:0, 2:0, 3:0, 4:0, 5:0}
            for rating in ratings:
                rating_dict[rating.rating] += 1
            avg_rating = sum(rating.rating for rating in ratings) / len(ratings)
            avg_rating = round(avg_rating, 1)
            stats = {'total_ratings': total_ratings, 'rating_dict': rating_dict, 'avg_rating': avg_rating}
        else:
            stats = {'total_ratings': 0, 'rating_dict': {1:0, 2:0, 3:0, 4:0, 5:0}, 'avg_rating':0}
        serializer = RatingSerializer(ratings, many=True, context={'request': request})
        return {"stats":stats, "data":serializer.data}
    
    def get_brandName(self, obj):
        return obj.brand.name
    def get_seriesName(self, obj):
        return obj.series.name if obj.series else None

class SeriesSerializer(serializers.ModelSerializer):
    class Meta:
        model = Series
        fields = ['id','name']

class EmiSerializer(serializers.ModelSerializer):
    class Meta:
        model = Emi
        fields = '__all__'

class AuctionSerializer(serializers.ModelSerializer):
    """An auction with what the page needs to run its price itself: the rule's numbers and the server's clock (sent
    beside the list as server_now). `price_now` is the price when this was sent, to the paisa."""
    product = serializers.SerializerMethodField()
    state = serializers.SerializerMethodField()
    price_now = serializers.SerializerMethodField()
    drop_hours = serializers.FloatField()

    class Meta:
        model = Auction
        fields = ['id', 'product', 'state', 'start_price', 'floor_price', 'drop_amount', 'drop_hours', 'starts_at',
                  'ends_at', 'price_now', 'sold_at', 'sold_price']

    def _now(self):
        return self.context.get('now')

    def get_state(self, obj):
        return obj.state(self._now())

    def get_price_now(self, obj):
        return str(obj.exact_price(self._now()))

    def get_product(self, obj):
        p = obj.product
        first = p.images.first()
        image = ProductImageSerializer(first, context=self.context).data.get('image') if first else None
        return {'product_id': p.product_id, 'name': p.name, 'price': p.price, 'old_price': p.old_price,
                'in_stock': p.in_stock, 'image': image}
