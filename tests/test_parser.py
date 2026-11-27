"""Run with: python tests/test_parser.py  (no Home Assistant needed)."""
import importlib.util
import pathlib

_path = pathlib.Path(__file__).parents[1] / "custom_components" / "stashcook" / "parser.py"
_spec = importlib.util.spec_from_file_location("parser", _path)
p = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p)

KIEV = """<b>Quick - oven while Harrison's at swimming (5:30-6:30)</b>
- 4 garlic chicken Kievs
- ~1kg Maris Piper potatoes
- Peas

Roasties: peel and chop potatoes, parboil 8 mins, shake, roast in hot oil 200°C / 180 fan ~45 mins. Kievs in for the last 25-30 mins. Peas on the side.

<b>Tonight:</b> make the Shepherd's Pie for tomorrow (see Tuesday) - make it big, it's Wednesday's lunch too."""

SHEP = """<b>Make ahead Monday night - reheat tonight after orchestra (Charlie 5-7)</b>
Makes enough for dinner + 2 lunches Wednesday.
- 1kg beef mince (2 packs)
- Grated cheddar for the top

Brown mince, add onion and carrot 5 mins, purée, then gravy/stock. Simmer 20 mins. Mash potatoes with butter and milk. Mince in dish, mash on top, cheese over. Fridge.
<b>Reheat:</b> 190°C / 170 fan for 35-40 mins till bubbling."""

SPLIT = """<b>Emma (home):</b> red pepper & tomato soup (Sunday prep) + part-baked baguette, 10 mins in the oven.

<b>Geraint (office day):</b> pack a wrap the night before - tortilla wrap, Greek chicken, salad, tzatziki. Roll tight in foil."""

PREP = """<b>Sunday prep (about 45 mins) - covers lunches Mon, Tue, Thu, Fri</b>

<b>Greek chicken</b>
- 1kg chicken thigh fillets
- Schwartz gyros mix, 1 tbsp oil
Toss thighs in the mix and oil. Roast 200°C / 180 fan for 25-30 mins till cooked through. Cool, slice, fridge in a tub. Keeps 4 days.

<b>Red pepper & tomato soup</b>
- 500g frozen sliced peppers
Soften onions and garlic 5 mins, add peppers 5 mins, add tomatoes and stock, simmer 20 mins, blend. Season. Fridge in 2 tubs (Tue + Fri)."""

LEFT = """<b>3 mins</b>
Leftover Shepherd's Pie from last night. Microwave until piping hot all the way through (3-4 mins, stir halfway). Peas on the side if you fancy."""


def test_titles():
    assert p.slot_for_title("Family Dinner - Chicken Kiev & Roasties") == ("dinner", "Chicken Kiev & Roasties")
    assert p.slot_for_title("Lunch Prep - Greek Chicken & Pepper Soup")[0] == "lunch_prep"
    assert p.slot_for_title("Lunch - Greek Chicken Pittas")[0] == "lunch"
    assert p.slot_for_title("School Dinner - Meatballs / Pasta") is None


def test_kiev():
    r = p.parse_description(KIEV)
    assert r["headline"].startswith("Quick - oven")
    assert p.badge_for(r["headline"]) == "Quick"
    assert [i["text"] for i in r["ingredients"]] == ["4 garlic chicken Kievs", "~1kg Maris Piper potatoes", "Peas"]
    assert len(r["method"]) == 2, r["method"]
    assert r["extras"][0]["label"] == "Tonight"
    assert p.prep_lines_for(r, tomorrow=False) == [
        "Make the Shepherd's Pie for tomorrow (see Tuesday) - make it big, it's Wednesday's lunch too."]


def test_shepherds():
    r = p.parse_description(SHEP)
    assert p.badge_for(r["headline"]) == "Make ahead"
    assert r["intro"] == ["Makes enough for dinner + 2 lunches Wednesday."]
    assert r["method"][-1].endswith("Fridge."), r["method"]
    assert r["extras"] == [{"label": "Reheat", "text": "190°C / 170 fan for 35-40 mins till bubbling."}]


def test_split():
    r = p.parse_description(SPLIT)
    assert r["headline"] is None
    s = p.lunch_split("Soup & Baguette / Chicken Wrap", r["extras"])
    assert [(x["who"], x["office"], x["title"]) for x in s] == [("Emma", False, "Soup & Baguette"), ("Geraint", True, "Chicken Wrap")]
    assert p.prep_lines_for(r, tomorrow=True) == ["Geraint: pack a wrap the night before (office day)"]


def test_prep_sections():
    r = p.parse_description(PREP)
    assert p.minutes_from(r["headline"]) == 45
    heads = [i["text"] for i in r["ingredients"] if i["header"]]
    assert heads == ["Greek chicken", "Red pepper & tomato soup"]
    assert r["method"][0].startswith("Greek chicken: Toss")
    assert any(m.startswith("Red pepper & tomato soup: Soften") for m in r["method"]), r["method"]


def test_leftovers():
    r = p.parse_description(LEFT)
    assert p.minutes_from(r["headline"]) == 3
    assert r["ingredients"] == []
    # No ingredient list: the paragraph is the method, not an intro.
    assert r["intro"] and not r["method"]
    assert p.badge_for(r["headline"], "Shepherd's Pie Leftovers") == "Leftovers"
    assert p.badge_for("Sunday roast") == "Roast"


# --- Plain format (from w/c 23 Nov 2026) -------------------------------------------------

WEDGES = """Swimming 5:30-6:30: get the wedges in at about 5:15.
Tesco 4 beef quarter pounders + 4 chicken quarter pounders, brioche rolls (8), mild cheese slices, ketchup & mayo.

HOMEMADE WEDGES (card: Recipe Cards / Dinners / Homemade Potato Wedges.pdf): 1kg Maris Piper (about 5), 3 tbsp oil, 3 garlic cloves bashed, 1 tbsp seasoning (optional), 1/2 tsp salt, 1/4 tsp pepper.
Oven 220C / 200C fan. Cut each potato into 6-8 wedges, toss with everything, single layer, roast 35-40 mins turning halfway.

Burgers: grill or air fryer 12-15 mins turning once (75C inside). Cheese on for the last minute."""

NOODLES = """MAKE AHEAD: slow cooker on LOW by 9am (orchestra 5-7).
400g chicken thigh fillets, 7 tbsp dark soy sauce, 7 tbsp honey, 1 tbsp cornflour mixed with 1 tbsp water, 4 garlic cloves minced, 4 tbsp sriracha (less for the boys), 100ml chicken stock, 1 tbsp hoisin, 1 tbsp grated ginger, 200g egg noodles, 2 spring onions.
1. Everything except noodles and spring onions into the slow cooker. Low 7-8 hrs.
2. Shred the chicken, stir.
3. Cook noodles, toss through, top with spring onions."""

KATSU = """New! Recipe card: Recipe Cards / Dinners / Chicken Katsu Curry.pdf
Sauce: 1 onion, 1 tbsp oil, 2 garlic cloves, 5g ginger, 1 tbsp mild curry powder, 2 tbsp plain flour, 500ml chicken stock, 2 tbsp soy, 2 tsp honey, 1 tsp vinegar, 1/2 tsp garam masala.
Chicken: 600g chicken thigh fillets, 75g flour, 2 eggs, 100g panko, 60ml oil. Serve with 300g basmati, 200g peas, 3 spring onions.
1. Oven 220C/200C fan. Rice on.
2. Soften onion 8 mins, add garlic, ginger, curry powder, flour. Whisk in stock, soy, honey, vinegar; simmer 10 mins, add garam masala, blend smooth.
Inspired by https://www.tesco.com/recipes/en-GB/recipe/chicken-katsu-curry"""

LASAGNE = """Stashcook: Traditional Family-friendly Lasagne.
500g lean beef mince, 1 jar (about 500g) tomato lasagne sauce, 1 jar (about 470g) white lasagne sauce, 6 lasagne sheets (about 100g), 75g grated cheddar. Garlic baguette.
1. Oven 200C / 180C fan. Brown the mince, add tomato sauce, simmer 5 mins.
2. Bake 30 mins until golden. Garlic bread in for the last 10."""

NAANS = """Tennis 6-7. About 30 mins with homemade naans.

NAANS (card: Recipe Cards / Dinners / Easy Yogurt Naans.pdf): 300g self-raising flour, 350g Greek-style yogurt, 1/4 tsp salt.
Mix and knead 1 min, split into 4, roll to about 20cm, dry-fry 2-3 mins a side until puffed."""


def test_plain_wedges():
    r = p.parse_description(WEDGES)
    assert r["headline"] == "Swimming 5:30-6:30: get the wedges in at about 5:15", r["headline"]
    assert r["cards"] == ["Homemade Potato Wedges"]
    items = [i["text"] for i in r["ingredients"]]
    assert items[0].startswith("Tesco 4 beef") and "Homemade wedges" in items, items
    assert any(m.startswith("Homemade wedges: Oven 220C") for m in r["method"]), r["method"]
    assert any(m.startswith("Burgers: grill") for m in r["method"]), r["method"]


def test_plain_noodles():
    r = p.parse_description(NOODLES)
    assert p.badge_for(r["headline"]) == "Make ahead", r["headline"]
    assert len(r["ingredients"]) == 11, r["ingredients"]
    assert r["method"][0].startswith("Everything except noodles") and len(r["method"]) == 3


def test_plain_katsu():
    r = p.parse_description(KATSU)
    assert r["headline"] is None
    assert r["cards"] == ["Chicken Katsu Curry"]
    assert r["source_url"] == "https://www.tesco.com/recipes/en-GB/recipe/chicken-katsu-curry"
    heads = [i["text"] for i in r["ingredients"] if i["header"]]
    assert heads == ["Sauce", "Chicken"], heads
    assert len(r["method"]) == 2


def test_plain_lasagne():
    r = p.parse_description(LASAGNE)
    assert r["stashcook_name"] == "Traditional Family-friendly Lasagne"
    assert len(r["ingredients"]) == 5 and len(r["method"]) == 2


def test_plain_naans():
    r = p.parse_description(NAANS)
    assert r["headline"].startswith("Tennis 6-7")
    assert r["cards"] == ["Easy Yogurt Naans"]
    assert [i["text"] for i in r["ingredients"]][:2] == ["Naans", "300g self-raising flour"]
    assert r["method"][0].startswith("Naans: Mix and knead"), r["method"]


def test_school_dinner():
    r = p.parse_school_dinner("School Dinner - Roast beef and yorkshire pudding / Pasta napolitana",
                              "Accompaniments of the day, Cheese and crackers and dried fruit, Fresh fruit")
    assert r == {"main": "Roast beef and yorkshire pudding", "alt": "Pasta napolitana",
                 "pudding": "Cheese and crackers and dried fruit, fresh fruit"}, r
    assert p.parse_school_dinner("Family Dinner - Pizza", "") is None
    keys = ["Fish fingers", "Jumbo fish finger", "Roast chicken", "Chicken curry and naan"]
    assert keys[p.best_name_match(keys, "Fish fingers")] == "Fish fingers"
    assert keys[p.best_name_match(keys, "Roast chicken")] == "Roast chicken"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
