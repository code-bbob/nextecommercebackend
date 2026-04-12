from django.contrib import admin
from .models import Blog

# Register your models here.

@admin.register(Blog)
class BlogAdmin(admin.ModelAdmin):
    list_display = ('title', 'author', 'date', 'category', 'is_featured_by_author', 'has_seo_data')
    list_filter = ('category', 'date', 'is_featured_by_author', 'author')
    search_fields = ('title', 'author', 'meta_keywords', 'meta_description')
    readonly_fields = ('id', 'created_display')
    
    fieldsets = (
        ('Basic Information', {
            'fields': ('title', 'author', 'date', 'category', 'image', 'content', 'id')
        }),
        ('SEO Optimization', {
            'fields': ('seo_title', 'meta_description', 'meta_keywords', 'is_featured_by_author'),
            'classes': ('collapse',),
            'description': 'Fill these fields to optimize for search engines. Featured posts will rank higher.'
        }),
    )
    
    def has_seo_data(self, obj):
        """Check if SEO fields are filled"""
        has_meta = bool(obj.meta_description and obj.meta_keywords and obj.seo_title)
        return '✓ Complete' if has_meta else '⚠ Incomplete'
    
    has_seo_data.short_description = 'SEO Status'
    
    def created_display(self, obj):
        return obj.date
    
    created_display.short_description = 'Published Date'
    
    def get_readonly_fields(self, request, obj=None):
        """Make ID readonly but allow editing on creation"""
        if obj:  # Editing existing object
            return self.readonly_fields + ('author',)
        return self.readonly_fields