import sys
from django.db import models
from userauth.models import User
import uuid
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal
from django.conf import settings
from django.utils import timezone
from django.db.models import Avg
from django.utils.text import slugify
from ckeditor.fields import RichTextField

# Create your models here.


class ProductQuerySet(models.QuerySet):
    def visible(self):
        """Products the shop shows: everything not marked hidden."""
        return self.filter(hidden=False)



class Product(models.Model):
    # product_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product_id = models.SlugField(primary_key=True, unique=True,blank=True,editable=False)
    name = models.CharField(max_length=300)
    seo_friendly_name = models.CharField(max_length=200, blank=True, null=True)
    emi = models.BooleanField(default=False)
    category = models.ForeignKey('Category', on_delete=models.CASCADE,null=True, related_name='products')
    sub_category = models.ForeignKey('SubCategory', on_delete=models.CASCADE,null=True,blank=True, related_name='products')
    brand = models.ForeignKey('Brand', on_delete=models.CASCADE,null=True, related_name='products')
    series = models.ForeignKey('Series', on_delete=models.CASCADE,null=True,blank=True, related_name='products')   
    deal = models.BooleanField(default=False)
    old_price = models.FloatField(null=True,blank=True)
    before_deal_price = models.FloatField(null=True,blank=True)
    price = models.IntegerField(default=0)
    description= RichTextField()
    meta_description = models.TextField(blank=True)
    meta_keywords = models.TextField(blank=True)
    published_date = models.DateField(default=timezone.now)
    is_available = models.BooleanField(default=True)
    in_stock = models.BooleanField(default=True)
    trending = models.BooleanField(default=False)
    best_seller = models.BooleanField(default=False)
    featured = models.BooleanField(default=False)
    hidden = models.BooleanField(default=False, help_text='Hidden products are kept but not shown, searchable or orderable in the shop.')

    objects = ProductQuerySet.as_manager()

    def __str__(self):
        return self.name
    def save(self, *args, **kwargs):
        if not self.product_id:
            # Use seo_friendly_name if it exists, otherwise use name
            slug_source = self.seo_friendly_name if self.seo_friendly_name else self.name
            self.product_id = slugify(slug_source)
            original_id = self.product_id
            num = 1
            while Product.objects.filter(product_id=self.product_id).exists():
                self.product_id = f"{original_id}-{num}"
                num += 1
        super().save(*args, **kwargs)

class Color(models.Model):
    name = models.CharField(max_length=50)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='colors')
    hex = models.CharField(max_length=7, blank=True, null=True)  # e.g., #FFFFFF

    def __str__(self):
        return f"{self.product.name} - {self.name}"

class Variant(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='variants')
    name = models.CharField(max_length=100)
    additional_price = models.FloatField(default=0)

    def __str__(self):
        return f"{self.product.name} - {self.name}"    

class ProductImage(models.Model):
    product = models.ForeignKey(Product, related_name="images", on_delete=models.CASCADE)
    image = models.ImageField(upload_to='shop/images', default='')
    color = models.ForeignKey(Color, on_delete=models.CASCADE, related_name='images', null=True, blank=True)
    # Photo order in the gallery; the first is the main photo everywhere in the shop
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'id']
    
    def __str__(self):
        return f"Image for {self.product.name} and color {self.color.name if self.color else 'N/A'}"
    
class ProductAttribute(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='attributes')
    attribute = models.CharField(max_length=50, blank=True, null=True)
    value = models.TextField(max_length=200,blank=True, null=True)


class Rating(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='ratings')
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    rating = models.IntegerField(default=0, choices=[(i, str(i)) for i in range(1, 6)])
    comment = models.CharField(max_length=100, blank=True)
    image = models.ImageField(upload_to='shop/images', blank=True, null=True)

    class Meta:
        unique_together = ('product', 'user')  # Ensure each user can only rate a product once

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

class Comment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    product = models.ForeignKey(Product, related_name='comments', on_delete=models.CASCADE)
    text = models.CharField(max_length=100)
    published_date = models.DateField(auto_now_add=True)

    def __str__(self):
        return self.text


class Repliess(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    comment = models.ForeignKey(Comment, related_name='replies', on_delete=models.CASCADE)#very important is related name
    text = models.CharField(max_length=100)
    published_date = models.DateField(auto_now_add=True)

class Brand(models.Model):
    name = models.CharField(max_length=50)
    category = models.ManyToManyField('Category', related_name='brands', null=True, blank=True)
    def __str__(self):
        return self.name
    
class Series(models.Model):
    name = models.CharField(max_length=50)
    brand = models.ForeignKey(Brand, on_delete=models.CASCADE, related_name='series')
    category = models.ForeignKey('Category', on_delete=models.CASCADE, related_name='series')
    def __str__(self):
        return self.name

class Category(models.Model):
    name = models.CharField(max_length=50)
    def __str__(self):
        return self.name
    
class SubCategory(models.Model):
    name = models.CharField(max_length=50)
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name='subcategories')
    def __str__(self):
        return self.name
    

class Emi(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='emis')
    brand = models.ForeignKey(Brand, on_delete=models.CASCADE, related_name='emis')
    applicant_firstName = models.CharField(max_length=100)
    applicant_middleName = models.CharField(max_length=100,blank=True,null=True)
    applicant_lastName = models.CharField(max_length=100)
    applicant_grandfathersName = models.CharField(max_length=100,blank=True,null=True)
    applicant_occupation = models.CharField(max_length=100)
    applicant_contactNumber = models.CharField(max_length=10)
    applicant_vdc = models.CharField(max_length=100)
    applicant_ward = models.CharField(max_length=10)
    applicant_city = models.CharField(max_length=100)
    applicant_citizenshipFront = models.FileField(upload_to='shop/emi',blank=True,null=True)
    applicant_citizenshipBack = models.FileField(upload_to='shop/emi',blank=True,null=True)
    applicant_passportPhoto = models.FileField(upload_to='shop/emi',blank=True,null=True)
    applicant_nid = models.FileField(upload_to='shop/emi',blank=True,null=True)
    guarantor_firstName = models.CharField(max_length=100)
    guarantor_middleName = models.CharField(max_length=100,blank=True,null=True)
    guarantor_lastName = models.CharField(max_length=100)
    guarantor_grandfathersName = models.CharField(max_length=100,blank=True,null=True)
    guarantor_occupation = models.CharField(max_length=100)
    guarantor_contactNumber = models.CharField(max_length=10)
    guarantor_vdc = models.CharField(max_length=100)
    guarantor_ward = models.CharField(max_length=10)
    guarantor_city = models.CharField(max_length=100)
    guarantor_citizenshipFront = models.FileField(upload_to='shop/emi',blank=True,null=True)
    guarantor_citizenshipBack = models.FileField(upload_to='shop/emi',blank=True,null=True)
    guarantor_passportPhoto = models.FileField(upload_to='shop/emi',blank=True,null=True)
    guarantor_nid = models.FileField(upload_to='shop/emi',blank=True,null=True)
    applicant_salaryCertificate = models.FileField(upload_to='shop/emi',blank=True,null=True)
    applicant_salaryCreditBankStatement = models.FileField(upload_to='shop/emi',blank=True,null=True)
    emiDuration = models.PositiveIntegerField()
    # interest_rate = models.FloatField()
    downpaymentAmount = models.FloatField()
    monthlyInstallment = models.FloatField()

    def __str__(self):
        return f"{self.product} - {self.duration} months"
    

# models.py
class PredefinedAttribute(models.Model):
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name='predefined_attributes')
    key = models.CharField(max_length=50)
    default_value = models.CharField(max_length=100, blank=True, null=True)

    def __str__(self):
        return f"{self.category.name} - {self.key}"

# models.py
from django.db.models.signals import post_save
from django.dispatch import receiver

from . import importstate

@receiver(post_save, sender=Product)
def create_default_attributes(sender, instance, created, **kwargs):
    # raw is set for fixture loads however loaddata is invoked (also from code, not only the CLI)
    if kwargs.get('raw') or 'loaddata' in sys.argv or 'migrate' in sys.argv:
        return
    # An import already carries the attribute rows from the source database, so
    # creating defaults here as well would duplicate every one of them.
    if importstate.import_in_progress():
        return
    if created:
        # Get predefined attributes for the product's category
        predefined_attrs = instance.category.predefined_attributes.all() if instance.category else []
        for predef in predefined_attrs:
            # Create a ProductAttribute with default value (if any)
            ProductAttribute.objects.create(
                product=instance,
                attribute=predef.key,
                value=predef.default_value or ''
            )

class PageStats(models.Model):
    visits = models.BigIntegerField(default=0)
    last_reset = models.DateField(auto_now_add=True)
    
    def save(self, *args, **kwargs):
        if not self.pk and PageStats.objects.exists():
        # if you'll not check for self.pk 
        # then error will also raised in update of exists model
            raise Exception('There is can be only one PageStats instance')
        return super(PageStats, self).save(*args, **kwargs)

    def __str__(self):
        return f"Visits: {self.visits}"


class Bundle(models.Model):
    """A set of products sold together for less. The saving is worked out live from the products' current
    prices, so it stays true when a price changes. Checkout takes it off whenever a cart holds a full set."""
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=120)
    tagline = models.CharField(max_length=200, blank=True, help_text='One line under the name, e.g. "Everything for a multi-day trek"')
    description = models.TextField(blank=True, help_text='Plain text; a blank line starts a new paragraph')
    price = models.PositiveIntegerField(help_text='What the whole set costs, in Rs')
    active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0, help_text='Lower comes first')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['position', '-created_at']

    def __str__(self):
        return self.name

    def lines(self):
        return [i for i in self.items.all()]

    @property
    def list_price(self):
        """What the items cost bought one by one, at their base price."""
        return sum(i.product.price * i.quantity for i in self.lines())

    @property
    def saving(self):
        return max(0, self.list_price - self.price)

    @property
    def available(self):
        lines = self.lines()
        return self.active and bool(lines) and all(i.product.in_stock for i in lines)


class BundleItem(models.Model):
    bundle = models.ForeignKey(Bundle, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, related_name='bundle_items', on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)
    why = models.CharField(max_length=160, blank=True, help_text='Why it is in the kit, shown beside it')
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'id']
        unique_together = ['bundle', 'product']

    def __str__(self):
        return f"{self.quantity} x {self.product} in {self.bundle}"


class Auction(models.Model):
    """One unit of a product sold at a falling price: the first order placed while it is live gets it.

    The price falls steadily from `start_price` by `drop_amount` every `drop_hours`, to the paisa, and stops at
    `floor_price`. With no `ends_at` it then waits at the floor until someone buys it; with one, it ends unsold then.
    The browser shows the same rule ticking; the order is charged `charge_price`, the price then rounded up to the rupee.
    Only sold and cancelled are stored: scheduled, live and ended follow from the clock (see `state`).
    """
    ACTIVE, SOLD, CANCELLED = 'active', 'sold', 'cancelled'
    STATUS_CHOICES = [(ACTIVE, 'Active'), (SOLD, 'Sold'), (CANCELLED, 'Cancelled')]

    product = models.ForeignKey(Product, related_name='auctions', on_delete=models.CASCADE)
    start_price = models.PositiveIntegerField(blank=True, help_text="Price when it starts. Blank: the product's price.")
    floor_price = models.PositiveIntegerField(help_text='The price never falls below this.')
    drop_amount = models.PositiveIntegerField(help_text='Rs the price falls ...')
    drop_hours = models.DecimalField(max_digits=8, decimal_places=3, help_text='... every this many hours, steadily.')
    starts_at = models.DateTimeField(default=timezone.now)
    ends_at = models.DateTimeField(null=True, blank=True, help_text='Optional. Blank: stays at the floor price until sold.')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=ACTIVE)
    sold_at = models.DateTimeField(null=True, blank=True)
    sold_price = models.PositiveIntegerField(null=True, blank=True)
    buyer = models.ForeignKey(User, related_name='auctions_won', on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['starts_at']

    def __str__(self):
        return f"Auction of {self.product} from {self.starts_at:%Y-%m-%d %H:%M}"

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.start_price is None and self.product_id:
            self.start_price = self.product.price
        errors = {}
        if self.start_price is not None and self.floor_price is not None and self.floor_price > self.start_price:
            errors['floor_price'] = 'The floor price must not be above the start price.'
        if not self.drop_amount:
            errors['drop_amount'] = 'The price must fall by something.'
        if self.drop_hours is not None and self.drop_hours <= 0:
            errors['drop_hours'] = 'Must be more than 0 hours.'
        if self.ends_at and self.starts_at and self.ends_at <= self.starts_at:
            errors['ends_at'] = 'Must be after the start.'
        if self.pk:
            # Once it has started, the price rule is fixed: the price comes from the time since the start, so a new
            # rate or start would move it back up under people who have it in their cart
            before = Auction.objects.filter(pk=self.pk).first()
            if before and before.starts_at <= timezone.now():
                for f in ('start_price', 'drop_amount', 'drop_hours', 'starts_at'):
                    if getattr(before, f) != getattr(self, f):
                        errors[f] = 'Fixed once the auction has started. Cancel it and start a new one instead.'
                if self.floor_price is not None and self.floor_price > before.floor_price:
                    errors['floor_price'] = 'Can only be lowered once the auction has started.'
        if self.product_id and self.status == self.ACTIVE:
            # One unfinished auction per product, so checkout always knows which one an order is buying
            others = Auction.objects.filter(product_id=self.product_id, status=self.ACTIVE).exclude(pk=self.pk)
            if any(a.state() in ('scheduled', 'live') for a in others):
                errors['product'] = 'This product already has an auction that has not finished.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.start_price is None:
            self.start_price = self.product.price
        super().save(*args, **kwargs)

    def _price(self, now):
        elapsed = max(Decimal(0), Decimal(str((now - self.starts_at).total_seconds())))
        fallen = Decimal(self.drop_amount) * elapsed / (Decimal(self.drop_hours) * 3600)
        return max(Decimal(self.floor_price), Decimal(self.start_price) - fallen)

    def exact_price(self, now=None):
        """The price at `now` to the paisa, rounded down as the page shows it."""
        return self._price(now or timezone.now()).quantize(Decimal('0.01'), rounding=ROUND_DOWN)

    def charge_price(self, now=None):
        """What an order placed at `now` pays: the price rounded up to the rupee."""
        return int(self._price(now or timezone.now()).to_integral_value(rounding=ROUND_CEILING))

    def state(self, now=None):
        """scheduled, live, ended (time ran out unsold), sold or cancelled."""
        if self.status != self.ACTIVE:
            return self.status
        now = now or timezone.now()
        if now < self.starts_at:
            return 'scheduled'
        if self.ends_at and now >= self.ends_at:
            return 'ended'
        return 'live'
