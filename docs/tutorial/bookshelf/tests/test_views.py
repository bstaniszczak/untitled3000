import pytest
from django.urls import reverse

from books.models import Author, Book


@pytest.fixture
def book(db) -> Book:
    author = Author.objects.create(name="Ursula K. Le Guin", born=1929)
    return Book.objects.create(
        title="A Wizard of Earthsea", author=author, published=1968, price_cents=1299
    )


def test_list_shows_the_books_in_stock(client, book: Book) -> None:
    response = client.get(reverse("books:list"))
    assert response.status_code == 200
    page = response.content.decode()
    assert "A Wizard of Earthsea" in page
    assert "13.64 €" in page


def test_sold_out_books_are_not_listed(client, book: Book) -> None:
    book.in_stock = False
    book.save()
    response = client.get(reverse("books:list"))
    assert "No books in stock." in response.content.decode()


def test_detail_page(client, book: Book) -> None:
    response = client.get(book.get_absolute_url())
    assert response.status_code == 200
    assert "by Ursula K. Le Guin, 1968" in response.content.decode()
