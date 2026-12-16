"""The synthetic page images of tests/golden (a letterhead bar, or a blank sheet)."""
from PIL import Image, ImageDraw


def draw(letterhead, path):
    image = Image.new("L", (170, 220), 255)
    if letterhead is not None:
        ImageDraw.Draw(image).rectangle((8, 4, 60 + 30 * letterhead, 18), fill=0)
    image.save(path)
    return path
