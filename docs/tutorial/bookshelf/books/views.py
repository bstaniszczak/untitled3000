from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render

from books.models import Book
from books.pricing import format_price, with_vat


def book_list(request):
    books = Book.objects.filter(in_stock=True).select_related("author")
    rows = [(book, format_price(with_vat(book.price_cents))) for book in books]
    return render(request, "books/book_list.html", {"rows": rows})


def book_detail(request, pk: int):
    book = get_object_or_404(Book, pk=pk)
    price = format_price(with_vat(book.price_cents))
    return render(request, "books/book_detail.html", {"book": book, "price": price})
