from app.parsing import date_from_alias, parse_date, parse_money, parse_priority, parse_rate


def test_danish_money():
    assert parse_money("55.000 DKK") == {"amount": 55000, "currency": "DKK", "text": "55.000 DKK"}
    assert parse_money("5.218.000 DKK")["amount"] == 5218000
    assert parse_money("1.234,50 EUR") == {"amount": 1234.5, "currency": "EUR", "text": "1.234,50 EUR"}


def test_numeric_money_uses_default_currency():
    parsed = parse_money(5328000, default_currency="DKK")
    assert parsed["amount"] == 5328000
    assert parsed["currency"] == "DKK"


def test_unparsed_money_keeps_text():
    parsed = parse_money("se akt")
    assert parsed["amount"] is None
    assert parsed["text"] == "se akt"


def test_blank_money_is_none():
    assert parse_money(None) is None
    assert parse_money("  ") is None
    assert parse_money("") is None


def test_interest_rate_keeps_zero_and_blank_is_missing():
    assert parse_rate("1.5") == 1.5
    assert parse_rate("1,5 %") == 1.5
    assert parse_rate("0") == 0.0
    assert parse_rate("") is None
    assert parse_rate(None) is None


def test_dates_from_alias_and_iso():
    assert date_from_alias("08.04.1976-10318-14") == "1976-04-08"
    assert date_from_alias("24.07.1896-907285-14") == "1896-07-24"
    assert parse_date("2020-01-01") == "2020-01-01"
    assert date_from_alias("not-a-date") is None
    assert parse_date("32.13.2020") is None


def test_priority_is_int_when_numeric():
    assert parse_priority("9") == 9
    assert parse_priority("1a") == "1a"
    assert parse_priority("") is None
