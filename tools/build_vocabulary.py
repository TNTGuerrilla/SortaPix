"""Build SortaPix's tag vocabulary from Open Images V7's boxable classes.

    python tools/build_vocabulary.py [--source CSV] [--out JSON] [--labels JSON]

The source list is Open Images V7's class-descriptions-boxable file (class
names are CC BY 4.0, Google), committed under tools/vocabulary/ so the build
works offline and cannot drift. Classes are dropped, renamed, and added by the
lists below; each list says why. The output is data/clip_vocabulary.json, the
tags SortaPix can give, and data/detector_labels.json, which says what tag each
class of the object detector becomes. After changing a list, rebuild both, run
tools/build_tag_vectors.py, and commit the results.
"""
import argparse
import csv
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = REPO / "tools" / "vocabulary" / "oidv7-class-descriptions-boxable.csv"
DEFAULT_OUT = REPO / "data" / "clip_vocabulary.json"
DEFAULT_LABELS = REPO / "data" / "detector_labels.json"

DROP = {
    # People and body parts: faces are handled by the face models, "person" is appended by the app.
    "Person", "Man", "Woman", "Boy", "Girl", "Human body", "Human arm", "Human ear", "Human eye",
    "Human face", "Human foot", "Human hair", "Human hand", "Human head", "Human leg",
    "Human mouth", "Human nose", "Beard",
    # Abstract taxonomy nodes that make poor tags.
    "Carnivore", "Mammal", "Invertebrate", "Marine invertebrates", "Marine mammal", "Land vehicle",
    "Auto part", "Dairy Product", "Personal care", "Plumbing fixture", "Bathroom accessory",
    "Kitchenware", "Tableware", "Office supplies", "Fashion accessory", "Luggage and bags",
    "Home appliance", "Kitchen appliance", "Kitchen utensil", "Medical equipment", "Container",
    "Moths and butterflies", "Seafood", "Shellfish", "Snack", "Fast food", "Baked goods",
    "Pastry", "Weapon", "Cosmetics", "Hiking equipment",
    # Weapons: a false positive on a family photo is worse than a miss.
    "Bomb", "Missile", "Handgun", "Rifle", "Shotgun", "Dagger", "Sword", "Cannon", "Tank",
    "Bow and arrow", "Rocket",
    # Near-duplicates that would split one thing across several tags.
    "Sofa bed", "Studio couch", "Loveseat", "Coffee cup", "Wall clock", "Digital clock",
    "Alarm clock", "Fedora", "Sombrero", "Sun hat", "Bicycle helmet", "Football helmet",
    "Cupboard", "Bathroom cabinet", "Filing cabinet", "Corded phone", "Taxi", "Limousine",
    "Bronze sculpture", "Bust", "Miniskirt", "Fixed-wing aircraft",
    "Kitchen knife", "Mixing bowl", "Platter", "Serving tray", "Submarine sandwich",
    "Bicycle wheel", "Swimwear", "Brown bear", "Polar bear", "Winter melon", "Common fig",
    # Rare in personal photos and easy to confuse with common things.
    "Isopod", "Tick", "Beaker", "Bidet", "Harpsichord", "Oboe", "Paper cutter",
    "Pencil sharpener", "Stretcher", "Cassette deck", "Fax", "Chime", "Maraca", "Squid",
    "Seahorse", "Rays and skates", "Scorpion", "Centipede", "Armadillo", "Porcupine",
    "Balance beam", "Horizontal bar", "Indoor rower", "Cocktail shaker", "Cooking spray",
    "Face powder", "Hair spray", "Swim cap", "Personal flotation device", "Hand dryer",
    "Facial tissue holder", "Bottle opener", "Can opener", "Pizza cutter", "Waffle iron",
    "Ratchet (Device)", "Grinder", "Torch", "Worm", "Segway", "Submarine", "Gondola", "Barge",
    "Organ (Musical Instrument)", "Bat (Animal)", "Garden Asparagus", "Honeycomb", "Skull",
    "Syringe", "Stethoscope", "Crutch", "Cake stand", "Spice rack", "Salt and pepper shakers",
    "Pressure cooker", "Slow cooker", "Food processor", "Paddle", "Scale",
    "Vehicle registration plate", "Door handle", "Power plugs and sockets", "Light switch",
    "Seat belt", "Brassiere", "Oyster", "Lynx", "Red panda", "Harbor seal", "Sea lion", "Otter",
    "Hippopotamus", "Rhinoceros", "Jaguar (Animal)", "Cheetah", "Magpie", "Raven",
    "Blue jay", "Canary", "Falcon", "Woodpecker", "Sparrow", "Ostrich", "Mule", "Alpaca",
    "Antelope", "Crown", "Tiara", "Snowplow", "Jacuzzi", "Convenience store", "Scoreboard",
    "Parking meter", "Squash (Plant)", "Cantaloupe", "Grapefruit", "Pomegranate", "Radish",
    "Artichoke", "Zucchini", "Lavender (Plant)", "Willow", "Maple", "Lily",
    "Common sunflower", "Rose", "Wine rack", "Chopsticks", "Measuring cup", "Ladle",
    "Whisk", "Spatula", "Cutting board", "Mixer", "Kettle", "Pitcher (Container)", "Jug",
    "Saucer", "Tart", "Guacamole", "Burrito", "Croissant", "Bagel", "Pretzel", "Cream",
    "Tin can", "Eraser", "Ruler", "Ring binder", "Stapler", "Pen", "Pencil case",
    "Adhesive tape", "Band-aid", "Diaper", "Toilet paper", "Paper towel", "Soap dispenser",
    "Toothbrush", "Lipstick", "Perfume", "Hair dryer", "Humidifier", "Heater",
    "Mechanical fan", "Training bench", "Dumbbell", "Punching bag", "Treadmill",
    "Stationary bicycle", "Cat furniture", "Dog bed", "Beehive", "Tree house", "Lantern",
    "Light bulb", "Flashlight", "Cricket ball", "Rugby ball", "Golf ball", "Tennis ball",
    "Volleyball (Ball)", "Table tennis racket", "Flying disc", "Bowling equipment",
    "Sports uniform", "Dice", "Coin", "Envelope", "Calculator", "Ipod", "Remote control",
}

RENAME = {
    "Ball (Object)": "ball", "Coffee (drink)": "coffee", "Drill (Tool)": "drill",
    "Lemon (plant)": "lemon", "Nail (Construction)": "nail", "Orange (fruit)": "orange",
    "Kitchen & dining room table": "dining table", "Computer keyboard": "keyboard",
    "Computer monitor": "monitor", "Mobile phone": "cell phone", "Cabinetry": "cabinet",
    "Chest of drawers": "dresser", "Footwear": "shoes", "Trousers": "pants",
    "Cattle": "cow", "Teddy bear": "stuffed animal", "Infant bed": "crib",
    "Waste container": "trash can", "Houseplant": "potted plant", "Musical keyboard": "piano keyboard",
    "Wood-burning stove": "wood stove", "Christmas tree": "christmas tree", "Tablet computer": "tablet",
    "Traffic sign": "road sign", "Mug": "mug",
}

# Common in personal photos but missing from Open Images. Open areas such as
# sky, grass, water, and snow are deliberately absent: box detectors almost
# never find them, and Places365 already covers scenes.
ADD = [
    "tractor", "farm equipment", "trailer", "lawn mower", "pickup truck", "RV", "fence", "gate",
    "sign", "cup", "gift", "santa claus", "costume", "fireworks", "rainbow",
    "moon", "sun", "blanket", "rug", "fan",
    "game controller", "video game console", "stroller", "car seat", "grill", "fishing rod",
    "trophy", "lego", "action figure", "baseball cap", "hoodie", "shed", "barn", "dock",
    "power tool", "toolbox", "workbench", "wheelbarrow", "hose", "bucket", "ladder",
]


# Classes the detector spells differently from the source list.
DETECTOR_SPELLING = {
    "Ball (Object)": "Ball", "Coffee (drink)": "Coffee", "Earring": "Earrings", "Egg": "Egg (Food)",
    "Lemon (plant)": "Lemon", "Orange (fruit)": "Orange",
}

# Dropped classes that the detector should still report, as another tag.
DETECTOR_MERGE = {"Airplane": "aircraft", "Coffee cup": "cup", "Mechanical fan": "fan"}


def read_names(source):
    with open(source, encoding="utf-8") as f:
        return [row[1] for row in csv.reader(f) if row and row[0].startswith("/m")]


def build_labels(source):
    """{detector class: tag}, without the classes that are dropped."""
    labels = {DETECTOR_SPELLING.get(name, name): RENAME.get(name, name.lower())
              for name in read_names(source) if name not in DROP}
    return dict(sorted({**labels, **DETECTOR_MERGE}.items()))


def build(source):
    names = read_names(source)

    missing = sorted(name for name in DROP | set(RENAME) if name not in names)
    if missing:
        sys.exit(f"Names in DROP or RENAME are not in the source list (typos?): {missing}")

    vocab = {RENAME.get(name, name.lower()) for name in names if name not in DROP}
    vocab.update(ADD)
    return sorted(vocab, key=str.lower)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", default=str(DEFAULT_SOURCE))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--labels", default=str(DEFAULT_LABELS))
    args = parser.parse_args()

    vocab = build(args.source)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(vocab, f, indent=4)
        f.write("\n")
    with open(args.labels, "w", encoding="utf-8") as f:
        json.dump(build_labels(args.source), f, indent=4)
        f.write("\n")
    print(f"{len(vocab)} terms written to {args.out}, and the detector's labels to {args.labels}")


if __name__ == "__main__":
    main()
