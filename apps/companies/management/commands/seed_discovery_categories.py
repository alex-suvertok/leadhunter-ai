"""Seed initial discovery categories for Ukraine e-commerce discovery."""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.companies.models import DiscoveryCategory

INITIAL_CATEGORIES = [
    {
        "name": "Clothing",
        "slug": "clothing",
        "description": "Ukrainian online clothing stores.",
        "search_queries": ["інтернет-магазин одягу Україна"],
        "is_active": True,
    },
    {
        "name": "Cosmetics",
        "slug": "cosmetics",
        "description": "Ukrainian online cosmetics stores.",
        "search_queries": ["інтернет-магазин косметики Україна"],
        "is_active": True,
    },
    {
        "name": "Furniture",
        "slug": "furniture",
        "description": "Ukrainian online furniture stores.",
        "search_queries": ["інтернет-магазин меблів Україна"],
        "is_active": True,
    },
    {
        "name": "Pet Supplies",
        "slug": "pet-supplies",
        "description": "Ukrainian online pet supplies stores.",
        "search_queries": ["інтернет-магазин зоотоварів Україна"],
        "is_active": True,
    },
    {
        "name": "Footwear",
        "slug": "footwear",
        "description": "Ukrainian online footwear stores.",
        "search_queries": ["інтернет-магазин взуття Україна"],
        "is_active": True,
    },
    {
        "name": "Home Goods",
        "slug": "home-goods",
        "description": "Ukrainian online home goods stores.",
        "search_queries": ["інтернет-магазин товарів для дому Україна"],
        "is_active": False,
    },
    {
        "name": "Electronics",
        "slug": "electronics",
        "description": "Ukrainian online electronics stores.",
        "search_queries": ["інтернет-магазин електроніки Україна"],
        "is_active": False,
    },
    {
        "name": "Kids Products",
        "slug": "kids-products",
        "description": "Ukrainian online kids products stores.",
        "search_queries": ["інтернет-магазин дитячих товарів Україна"],
        "is_active": False,
    },
    {
        "name": "Auto Products",
        "slug": "auto-products",
        "description": "Ukrainian online auto products stores.",
        "search_queries": ["інтернет-магазин автотоварів Україна"],
        "is_active": False,
    },
    {
        "name": "Groceries",
        "slug": "groceries",
        "description": "Ukrainian online grocery stores.",
        "search_queries": ["інтернет-магазин продуктів Україна"],
        "is_active": False,
    },
]


class Command(BaseCommand):
    help = "Seed initial discovery categories (idempotent)."

    def handle(self, *args, **options):
        created_count = 0
        existing_count = 0

        with transaction.atomic():
            for payload in INITIAL_CATEGORIES:
                obj, created = DiscoveryCategory.objects.get_or_create(
                    slug=payload["slug"],
                    defaults={
                        "name": payload["name"],
                        "description": payload["description"],
                        "search_queries": payload["search_queries"],
                        "is_active": payload["is_active"],
                    },
                )
                if created:
                    created_count += 1
                else:
                    existing_count += 1
                    # Do not overwrite user-modified settings unnecessarily.
                    # Only fill missing essential data if empty.
                    changed = False
                    if not obj.search_queries and payload["search_queries"]:
                        obj.search_queries = payload["search_queries"]
                        changed = True
                    if not obj.description and payload["description"]:
                        obj.description = payload["description"]
                        changed = True
                    if not obj.name:
                        obj.name = payload["name"]
                        changed = True
                    if changed:
                        obj.save()

        self.stdout.write(
            self.style.SUCCESS(
                f"Discovery categories seeded. Created: {created_count}, existing: {existing_count}."
            )
        )
