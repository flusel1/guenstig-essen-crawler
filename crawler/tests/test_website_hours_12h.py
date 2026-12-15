from guenstig_crawler.website_hours import _hhmm, clean_hours, looks_like_12h_misread


def test_hhmm_englisch_am_pm():
    assert _hhmm("05:00 PM") == "17:00"
    assert _hhmm("5 pm") == "17:00"
    assert _hhmm("11:30 AM") == "11:30"
    assert _hhmm("12:00 PM") == "12:00"
    assert _hhmm("12:30 AM") == "00:30"
    assert _hhmm("9:00 p.m.") == "21:00"
    assert _hhmm("17:00:00") == "17:00"
    assert _hhmm("17:00") == "17:00"
    assert _hhmm("13:00 PM") is None


def test_clean_hours_chalet():
    raw = [{"day": 2, "from": "05:00 PM", "to": "09:00 PM"},
           {"day": 3, "from": "11:30 AM", "to": "2:00 PM"}]
    assert clean_hours(raw) == {"2": [["17:00", "21:00"]], "3": [["11:30", "14:00"]]}


def test_verdacht_auf_alten_fehler():
    assert looks_like_12h_misread({"2": [["05:00", "09:00"]]})          # Chalet
    assert looks_like_12h_misread({"2": [["11:30", "02:00"], ["05:00", "10:00"]]})  # Troja
    assert looks_like_12h_misread({"1": [["08:00", "06:00"]]})          # Café 8 AM–6 PM
    assert not looks_like_12h_misread({"5": [["12:00", "01:00"]]})      # Bistro bis 1 Uhr
    assert not looks_like_12h_misread({"6": [["00:00", "00:00"]]})
    assert looks_like_12h_misread({"2": [["11:00", "11:00"]]})          # Istanbul
    assert not looks_like_12h_misread({"2": [["11:30", "14:30"], ["17:30", "22:00"]]})
    assert not looks_like_12h_misread({"5": [["18:00", "02:00"]]})      # Bar bis 2 Uhr
    assert not looks_like_12h_misread({"1": [["07:00", "11:00"]]})      # Frühstückscafé
    assert not looks_like_12h_misread({})
