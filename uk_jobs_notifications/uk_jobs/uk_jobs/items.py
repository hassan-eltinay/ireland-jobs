# Define here the models for your scraped items
#
# See documentation in:
# https://docs.scrapy.org/en/latest/topics/items.html

import scrapy


class UkJobItem(scrapy.Item):
    title = scrapy.Field()
    link = scrapy.Field()
    published_date = scrapy.Field()
