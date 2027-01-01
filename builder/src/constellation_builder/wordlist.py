"""The words a constellation can be named with when its photos have no captions (ADR 0010).

Written for this project: things, places and moments that people take pictures of. Rules for a new word:

- a noun that a picture can show, and that is a good name by itself ("Beach", not "nice" or "travel");
- one meaning: "crane" and "bat" are out. The search gets the word alone, without the meaning you had in mind;
- never a word that hurts when it lands on somebody's family. The search always answers, also when nothing in the
  library fits, so every word here can end up on photos of people. That is why there are no monkeys or pigs, no words
  for bodies, looks, age, origin, belief or illness, and no hospital, funeral, prison or war;
- a more general word next to the precise ones is fine ("Bird" and "Owl"): the best fit wins.

A change here makes the next refit ask Immich again; names that are given already stay.
"""

from __future__ import annotations

_TEXT = """
beach, sea, waves, island, cliff, harbour, lighthouse, pier, sailing boat, ship, ferry, canoe, rowing boat, surfing,
diving, coral reef, fishing, seashell, sandcastle, palm tree, swimming pool, water slide,

mountain, snowy mountain, glacier, volcano, canyon, desert, sand dunes, valley, hill, cave, rocks, waterfall, river,
lake, pond, swamp, canal, forest, forest path, tree, autumn leaves, blossom, meadow, field, wheat field, vineyard,
countryside, moss, fern, cactus,

sunset, sunrise, blue sky, clouds, storm, lightning, rainbow, rain, fog, snow, frost, ice, starry sky, moon,
northern lights, night sky,

flower, rose, tulip, sunflower, daisy, orchid, lavender, poppy, lily, bouquet, houseplant, garden, greenhouse,
vegetable garden, mushroom, berries,

dog, puppy, cat, kitten, rabbit, hamster, guinea pig, horse, donkey, cow, sheep, goat, chicken, duck, goose, swan,
bird, parrot, owl, eagle, seagull, pigeon, penguin, peacock, flamingo, stork, deer, fox, squirrel, hedgehog, bear,
wolf, elephant, giraffe, zebra, lion, tiger, camel, kangaroo, seal, dolphin, whale, shark, fish, aquarium, jellyfish,
crab, turtle, frog, lizard, snake, crocodile, butterfly, bee, dragonfly, beetle, spider, snail, zoo, farm, bird nest,

breakfast, lunch, dinner table, barbecue, picnic, restaurant, pizza, pasta, burger, sandwich, sushi, soup, salad,
steak, seafood, noodles, rice, curry, cheese, bread, baking, cookies, pancakes, waffles, cake, birthday cake, cupcake,
pie, chocolate, ice cream, fruit, apple, strawberry, orange fruit, banana, grapes, watermelon, vegetables, tomato,
pumpkin, coffee, tea, beer, wine, cocktail, bar, cafe, bakery,

city, skyline, skyscraper, street, alley, square, city at night, traffic, market, shop, supermarket, shopping mall,
village, old town, house, apartment building, balcony, door, window, roof, brick wall, stairs, tower, castle, palace,
ruins, church, cathedral, church interior, stained glass, temple, mosque, monastery, monument, statue, fountain,
bridge, tunnel, dam, windmill, wind turbine, factory, construction site, warehouse, barn, wooden cabin, cemetery,
park, bench, playground, swing, slide, amusement park, roller coaster, ferris wheel, carousel, graffiti, street sign,

living room, sofa, fireplace, kitchen, bathroom, bedroom, bed, dining room, office, desk, bookshelf, library,
classroom, workshop, garage, attic, hallway, stairwell, chair, table, lamp, candle, clock, mirror, curtains, carpet,
moving boxes, renovation, tools, sewing, knitting, laundry,

car, vintage car, racing car, truck, bus, tram, motorcycle, scooter, bicycle, train, steam train, train station,
railway track, metro, airport, airplane, view from an airplane window, helicopter, hot air balloon, drone photo,
tractor, camper van, tent, campfire, camping, road, highway, parking lot, gas station, suitcase, hotel room,

birthday party, wedding, bride, wedding rings, graduation, Christmas tree, Christmas lights, Christmas market, presents,
Easter eggs, Halloween, carnival, costume party, parade, fireworks, party, dancing, concert, festival, stage, theatre,
circus, ballet, orchestra, choir, band, guitar, piano, drums, violin, museum, exhibition,

football match, basketball, volleyball, tennis, golf, hockey, rugby, baseball, table tennis, bowling, billiards,
gymnastics, running race, cycling race, swimming, skiing, snowboarding, sledding, ice skating, snowman, hiking,
rock climbing, horse riding, skateboarding, martial arts, gym, stadium, trophy, medal, chess, board game, playing cards,

baby, children, family portrait, group photo, selfie, portrait, crowd, meeting, lecture, classmates, picnic in the park,
toys, teddy bear, doll, building blocks, model train, stroller, puzzle, balloon, bubbles, kite,

painting, drawing, child's drawing, sculpture, pottery, poster, map, book, newspaper, handwriting, letter, document,
receipt, business card, ticket, barcode, whiteboard, presentation slide, chart, screenshot, chat messages, website,
computer screen, laptop, keyboard, phone, television, video game, camera, typewriter, radio, circuit board, cables,
robot, telescope, microscope, wristwatch, jewellery, necklace, glasses, shoes, hat, dress, suit, handbag, umbrella,
coins, stamps, keys, black and white photo, old photograph, pattern, fabric, wood texture, blurry photo, dark photo
"""

#: As they go to Immich, in this order.
WORDS: tuple[str, ...] = tuple(w for w in (" ".join(part.split()) for part in _TEXT.split(",")) if w)
