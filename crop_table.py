"""What a pot agent can look up about its crop: FAO-56 Table 22, plus groups for unlisted plants.

Source: https://www.fao.org/4/X0490E/x0490e0e.htm (Table 22), read 21 December 2026.
Each entry is (depletion fraction p, shallowest and deepest maximum root depth in metres).
The stress line is 100 x (1 - p). FAO gives p for about 5 mm/day of crop water use in the field;
for a pot it is a starting estimate. Root depth is background only: a pot's water span comes from
its own calibration. The names Tomato, Lettuce, Pepper and Wheat match tags already registered.
"""
from dataclasses import dataclass

TABLE = {
    # Small vegetables
    'Broccoli': (.45, .4, .6), 'Brussels sprouts': (.45, .4, .6), 'Cabbage': (.45, .5, .8),
    'Carrot': (.35, .5, 1.0), 'Cauliflower': (.45, .4, .7), 'Celery': (.20, .3, .5),
    'Garlic': (.30, .3, .5), 'Lettuce': (.30, .3, .5), 'Onion': (.30, .3, .6),
    'Spinach': (.20, .3, .5), 'Radish': (.30, .3, .5),
    # Tomato family
    'Eggplant': (.45, .7, 1.2), 'Pepper': (.30, .5, 1.0), 'Tomato': (.40, .7, 1.5),
    # Cucumber family
    'Cantaloupe': (.45, .9, 1.5), 'Cucumber': (.50, .7, 1.2), 'Pumpkin': (.35, 1.0, 1.5),
    'Zucchini': (.50, .6, 1.0), 'Sweet melon': (.40, .8, 1.5), 'Watermelon': (.40, .8, 1.5),
    # Roots and tubers
    'Beetroot': (.50, .6, 1.0), 'Cassava': (.35, .5, .8), 'Parsnip': (.40, .5, 1.0),
    'Potato': (.35, .4, .6), 'Sweet potato': (.65, 1.0, 1.5), 'Turnip': (.50, .5, 1.0),
    'Sugar beet': (.55, .7, 1.2),
    # Legumes
    'Green bean': (.45, .5, .7), 'Dry bean': (.45, .6, .9), 'Lima bean': (.45, .8, 1.2),
    'Chickpea': (.50, .6, 1.0), 'Faba bean': (.45, .5, .7), 'Cowpea': (.45, .6, 1.0),
    'Peanut': (.50, .5, 1.0), 'Lentil': (.50, .6, .8), 'Pea': (.35, .6, 1.0),
    'Soybean': (.50, .6, 1.3),
    # Perennial vegetables
    'Artichoke': (.45, .6, .9), 'Asparagus': (.45, 1.2, 1.8), 'Mint': (.40, .4, .8),
    'Strawberry': (.20, .2, .3),
    # Fibre and oil crops
    'Cotton': (.65, 1.0, 1.7), 'Flax': (.50, 1.0, 1.5), 'Sisal': (.80, .5, 1.0),
    'Castor bean': (.50, 1.0, 2.0), 'Rapeseed': (.60, 1.0, 1.5), 'Safflower': (.60, 1.0, 2.0),
    'Sesame': (.60, 1.0, 1.5), 'Sunflower': (.45, .8, 1.5),
    # Cereals
    'Barley': (.55, 1.0, 1.5), 'Oats': (.55, 1.0, 1.5), 'Wheat': (.55, 1.0, 1.5),
    'Winter wheat': (.55, 1.5, 1.8), 'Maize': (.55, 1.0, 1.7), 'Sweet corn': (.50, .8, 1.2),
    'Millet': (.55, 1.0, 2.0), 'Sorghum': (.55, 1.0, 2.0), 'Rice': (.20, .5, 1.0),
    # Forages and sugar cane
    'Alfalfa': (.55, 1.0, 2.0), 'Bermuda grass': (.55, 1.0, 1.5), 'Clover': (.50, .6, .9),
    'Ryegrass': (.60, .6, 1.0), 'Sudan grass': (.55, 1.0, 1.5), 'Lawn grass': (.40, .5, 1.0),
    'Sugar cane': (.65, 1.2, 2.0),
    # Tropical, berries and trees
    'Banana': (.35, .5, .9), 'Cacao': (.30, .7, 1.0), 'Coffee': (.40, .9, 1.5),
    'Date palm': (.50, 1.5, 2.5), 'Palm tree': (.65, .7, 1.1), 'Pineapple': (.50, .3, .6),
    'Rubber tree': (.40, 1.0, 1.5), 'Tea': (.40, .9, 1.5), 'Berry bush': (.50, .6, 1.2),
    'Table grape': (.35, 1.0, 2.0), 'Wine grape': (.45, 1.0, 2.0), 'Hops': (.50, 1.0, 1.2),
    'Almond': (.40, 1.0, 2.0), 'Apple': (.50, 1.0, 2.0), 'Peach': (.50, 1.0, 2.0),
    'Avocado': (.70, .5, 1.0), 'Citrus': (.50, 1.2, 1.5), 'Conifer': (.70, 1.0, 1.5),
    'Kiwi': (.35, .7, 1.3), 'Olive': (.65, 1.2, 1.7), 'Pistachio': (.40, 1.0, 1.5),
    'Walnut': (.50, 1.7, 2.4),
}

# Estimates for plants Table 22 doesn't list, each based on listed crops of the same kind.
GROUPS = {
    'Leafy plants and herbs': .30,    # lettuce .30; spinach and celery .20; mint .40
    'Fruiting vegetables': .35,       # pepper .30, tomato .40, between them
    'Grains and grasses': .55,        # wheat, barley, oats, maize .55
    'Dry-tolerant plants': .70,       # avocado and conifers .70; sweet potato .65; sisal .80
}


@dataclass(frozen=True)
class CropKnowledge:
    name: str
    depletion: float
    source: str              # 'FAO-56' or 'group'
    group: str | None = None

    @property
    def stress_line(self):
        return round(100 * (1 - self.depletion), 6)


def look_up(name, group=None):
    """What is known about a crop, or None. A chosen group always sets the numbers, so the typed
    name is only a label and a spelling mistake can't change the watering."""
    if not isinstance(name, str) or not name.strip():
        return None
    if group:
        return CropKnowledge(name.strip()[:40], GROUPS[group], 'group', group) if isinstance(group, str) and group in GROUPS else None
    return CropKnowledge(name, TABLE[name][0], 'FAO-56') if name in TABLE else None
