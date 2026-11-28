from django.http import JsonResponse

from catalog.pricing import with_vat


def price(request, cents: int):
    total = with_vat(cents)
    return JsonResponse({"net": cents, "gross": total})
