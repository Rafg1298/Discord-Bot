import discord
from discord.ext import commands, tasks
import aiohttp
import asyncio
from datetime import datetime, timedelta
import json
import os
from bs4 import BeautifulSoup
import re
import sqlite3
from typing import List, Dict, Optional
import logging
import dotenv
from urllib.parse import quote_plus
import feedparser


# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Bot configuration
dotenv.load_dotenv()
BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN")
GUILD_ID = int(os.getenv('GUILD_ID', 0))  # Your server ID

# Initialize bot
intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix='!', intents=intents)

class NewsDatabase:
    def __init__(self, db_path: str = 'news_bot.db'):
        self.db_path = db_path
        self.init_database()
    
    def init_database(self):
        """Initialize SQLite database with required tables"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # User interests table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS user_interests (
                user_id INTEGER,
                interest TEXT,
                PRIMARY KEY (user_id, interest)
            )
        ''')
        
        # Cached articles table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cached_articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                interest TEXT,
                title TEXT,
                url TEXT,
                summary TEXT,
                date_added TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(url)
            )
        ''')
        
        conn.commit()
        conn.close()
    
    def add_user_interest(self, user_id: int, interest: str):
        """Add an interest for a user"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute('INSERT OR IGNORE INTO user_interests VALUES (?, ?)', 
                      (user_id, interest.lower()))
        conn.commit()
        conn.close()
    
    def remove_user_interest(self, user_id: int, interest: str):
        """Remove an interest for a user"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute('DELETE FROM user_interests WHERE user_id = ? AND interest = ?', 
                      (user_id, interest.lower()))
        conn.commit()
        conn.close()
    
    def get_user_interests(self, user_id: int) -> List[str]:
        """Get all interests for a user"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute('SELECT interest FROM user_interests WHERE user_id = ?', (user_id,))
        interests = [row[0] for row in cursor.fetchall()]
        conn.close()
        return interests
    
    def cache_article(self, interest: str, title: str, url: str, summary: str, source: str = ""):
        """Cache an article"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR IGNORE INTO cached_articles (interest, title, url, summary)
            VALUES (?, ?, ?, ?)
        ''', (interest, title, url, summary))
        conn.commit()
        conn.close()
    
    def get_cached_articles(self, interest: str, hours: int = 24) -> List[Dict]:
        """Get cached articles for an interest from the last X hours"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cutoff_time = datetime.now() - timedelta(hours=hours)
        cursor.execute('''
            SELECT title, url, summary FROM cached_articles 
            WHERE interest = ? AND date_added > ? 
            ORDER BY date_added DESC
        ''', (interest, cutoff_time))
        
        articles = []
        for row in cursor.fetchall():
            articles.append({
                'title': row[0],
                'url': row[1],
                'summary': row[2]
            })
        conn.close()
        return articles

class NewsScraper:
    def __init__(self):
        self.session = None
        self.rss_feeds = {
            'general': [
                'https://rss.app/feeds/2zAnQha8c6VY7cRR.xml',
                'http://feeds.bbci.co.uk/news/rss.xml',
                'https://rss.nytimes.com/services/xml/rss/nyt/Americas.xml',
                'https://feeds.reuters.com/reuters/topNews'
            ],
            'technology': [
                'https://feeds.feedburner.com/TechCrunch',
                'https://www.wired.com/feed',
                'https://www.techradar.com/rss',
                'https://feeds.arstechnica.com/arstechnica/index'
            ],
            'science': [
                'https://www.science.org/rss/news_current.xml',
                'https://feeds.nature.com/nature/rss/current'
            ],
            'sports': [
                'http://feeds.bbci.co.uk/sport/rss.xml',
                'https://www.espn.com/espn/rss/news',
                'https://bleacherreport.com/articles/feed?tag_id=16'
            ],
            'streaming/gaming': [
                'https://www.theverge.com/rss/index.xml',
                'https://www.cnet.com/rss/news/',
                'https://www.polygon.com/rss/index.xml',
                'https://rss.app/feeds/gQoVQbvpLopxqha2.xml',
                'https://www.gamespot.com/feeds/news/'
                'https://www.pcgamer.com/rss/'
            ],
        }
    
    async def init_session(self):
        """Initialize aiohttp session"""
        if not self.session:
            self.session = aiohttp.ClientSession(
                headers={'User-Agent': 'Mozilla/5.0 (compatible; NewsBot/1.0)'},
                timeout=aiohttp.ClientTimeout(total=30)
            )
    
    async def close_session(self):
        """Close aiohttp session"""
        if self.session:
            await self.session.close()
    
    async def search_news_api(self, query: str, max_articles: int = 5) -> List[Dict]:
        """Search for news using Google News RSS"""
        await self.init_session()
        articles = []
        try:
            rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}"
            async with self.session.get(rss_url) as response:
                if response.status == 200:
                    content = await response.text()
                    feed = feedparser.parse(content)
                    for entry in feed.entries[:max_articles]:
                        title = entry.get('title', 'No title')
                        url = entry.get('link', '')
                        summary = entry.get('summary', entry.get('description', 'No summary available'))
                        summary = BeautifulSoup(summary, 'html.parser').get_text()
                        articles.append({
                            'title': title[:200],
                            'url': url,
                            'summary': summary[:300],
                            'source': 'Google News'
                        })
        except Exception as e:
            logger.error(f"Error searching news: {e}")
        return articles
    
    async def fetch_rss_news(self, interest: str, max_articles: int = 5) -> List[Dict]:
        """Fetch news from RSS feeds"""
        articles = []
        feeds = self.rss_feeds.get(interest.lower())
        if not feeds:
            return []  # No RSS feeds for this interest
        
        for feed_url in feeds[:2]:  # Limit to 2 feeds to avoid rate limits
            try:
                await self.init_session()
                async with self.session.get(feed_url) as response:
                    if response.status == 200:
                        content = await response.text()
                        feed = feedparser.parse(content)
                        
                        for entry in feed.entries[:max_articles//2]:
                            title = entry.get('title', 'No title')
                            url = entry.get('link', '')
                            summary = entry.get('summary', entry.get('description', 'No summary available'))
                            
                            # Clean HTML from summary
                            summary = BeautifulSoup(summary, 'html.parser').get_text()
                            
                            articles.append({
                                'title': title[:200],
                                'url': url,
                                'summary': summary[:300],
                                'source': feed.feed.get('title', 'RSS Feed')
                            })
                            
            except Exception as e:
                logger.error(f"Error fetching RSS feed {feed_url}: {e}")
        
        return articles
    
    async def get_news(self, interest: str, max_articles: int = 5) -> List[Dict]:
        """Get news articles for a given interest"""
        articles = []
        
        # Try RSS feeds
        rss_articles = await self.fetch_rss_news(interest, max_articles//2)
        articles.extend(rss_articles)
        
        search_articles = await self.search_news_api(interest, max_articles - len(articles))
        articles.extend(search_articles)
        # Remove duplicates by URL
        seen = set()
        unique_articles = []
        for article in articles:
            if article['url'] not in seen:
                unique_articles.append(article)
                seen.add(article['url'])
        return unique_articles[:max_articles]

# Initialize global instances
db = NewsDatabase()
scraper = NewsScraper()

@bot.event
async def on_ready():
    """Bot startup event"""
    logger.info(f'{bot.user} has connected to Discord!')
    # Start the periodic news update task
    if not update_news_cache.is_running():
        update_news_cache.start()

@bot.command(name='add_interest')
async def add_interest(ctx, *, interest: str):
    """Add a news interest for the user"""
    if not interest:
        await ctx.send("Please provide an interest to add. Example: `!add_interest technology`")
        return
    
    db.add_user_interest(ctx.author.id, interest)
    await ctx.send(f"✅ Added '{interest}' to your interests!")

@bot.command(name='remove_interest')
async def remove_interest(ctx, *, interest: str):
    """Remove a news interest for the user"""
    if not interest:
        await ctx.send("Please provide an interest to remove. Example: `!remove_interest technology`")
        return
    
    db.remove_user_interest(ctx.author.id, interest)
    await ctx.send(f"❌ Removed '{interest}' from your interests!")

@bot.command(name='my_interests')
async def my_interests(ctx):
    """Show user's current interests"""
    interests = db.get_user_interests(ctx.author.id)
    
    if interests:
        interests_list = '\n'.join([f"• {interest}" for interest in interests])
        embed = discord.Embed(
            title="📰 Your News Interests",
            description=interests_list,
            color=0x00ff00
        )
    else:
        embed = discord.Embed(
            title="📰 Your News Interests",
            description="You haven't added any interests yet. Use `!add_interest <topic>` to add one!",
            color=0xff9900
        )
    
    await ctx.send(embed=embed)

@bot.command(name='news')
async def get_news(ctx, *, interest: str = None):
    """Get latest news for a specific interest or user's interests"""
    try:
        if interest:
            # Get news for specific interest
            articles = await scraper.get_news(interest, 3)
            
            if articles:
                embed = discord.Embed(
                    title=f"📰 Latest News: {interest.title()}",
                    color=0x0099ff
                )
                
                for i, article in enumerate(articles, 1):
                    embed.add_field(
                        name=f"{i}. {article['title'][:100]}{'...' if len(article['title']) > 100 else ''}",
                        value=f"{article['summary'][:150]}{'...' if len(article['summary']) > 150 else ''}\n[Read more]({article['url']})",
                        inline=False
                    )
                
                embed.set_footer(text=f"Sources: {', '.join(set([a['source'] for a in articles]))}")
            else:
                embed = discord.Embed(
                    title="📰 No News Found",
                    description=f"Sorry, I couldn't find any recent news about '{interest}'.",
                    color=0xff0000
                )
        else:
            # Get news for user's interests
            interests = db.get_user_interests(ctx.author.id)
            
            if not interests:
                await ctx.send("You haven't added any interests yet. Use `!add_interest <topic>` to add one, or use `!news <topic>` to search for specific news.")
                return
            
            embed = discord.Embed(
                title="📰 Your Personalized News",
                color=0x0099ff
            )
            
            for interest in interests[:4]:  # Limit to 3 interests to avoid embed limits
                articles = await scraper.get_news(interest, 2)
                
                if articles:
                    article_text = ""
                    for article in articles:
                        article_text += f"• [{article['title'][:60]}{'...' if len(article['title']) > 60 else ''}]({article['url']})\n"
                    
                    embed.add_field(
                        name=f"🔸 {interest.title()}",
                        value=article_text,
                        inline=False
                    )
        
        await ctx.send(embed=embed)
    except Exception as e:
        logger.error(f"Error in !news command: {e}")
        await ctx.send("❌ An error occurred while fetching news.")

@bot.command(name='trending')
async def trending_news(ctx):
    """Get trending/general news"""
    articles = await scraper.get_news("breaking news", 5)
    
    if articles:
        embed = discord.Embed(
            title="📈 Trending News",
            color=0xff6600
        )
        
        for i, article in enumerate(articles, 1):
            embed.add_field(
                name=f"{i}. {article['title'][:100]}{'...' if len(article['title']) > 100 else ''}",
                value=f"{article['summary'][:150]}{'...' if len(article['summary']) > 150 else ''}\n[Read more]({article['url']})",
                inline=False
            )
        
        embed.set_footer(text=f"Sources: {', '.join(set([a['source'] for a in articles]))}")
    else:
        embed = discord.Embed(
            title="📈 No Trending News",
            description="Sorry, I couldn't fetch trending news at the moment.",
            color=0xff0000
        )
    
    await ctx.send(embed=embed)

@bot.command(name='help_news')
async def help_news(ctx):
    """Show help information for the news bot"""
    embed = discord.Embed(
        title="📰 News Bot Help",
        description="Here are all the available commands:",
        color=0x00ff00
    )
    
    commands_info = [
        ("!add_interest <topic>", "Add a news topic to your interests"),
        ("!remove_interest <topic>", "Remove a topic from your interests"),
        ("!my_interests", "Show your current interests"),
        ("!news", "Get news for your interests"),
        ("!news <topic>", "Get news for a specific topic"),
        ("!trending", "Get trending/breaking news"),
        ("!help_news", "Show this help message")
    ]
    
    for command, description in commands_info:
        embed.add_field(name=command, value=description, inline=False)
    
    embed.set_footer(text="News is updated automatically every hour!")
    await ctx.send(embed=embed)

@tasks.loop(hours=1)
async def update_news_cache():
    """Periodically update news cache for all user interests"""
    try:
        conn = sqlite3.connect(db.db_path)
        cursor = conn.cursor()
        cursor.execute('SELECT DISTINCT interest FROM user_interests')
        interests = [row[0] for row in cursor.fetchall()]
        conn.close()
        
        for interest in interests:
            articles = await scraper.get_news(interest, 5)
            for article in articles:
                db.cache_article(
                    interest=interest,
                    title=article['title'],
                    url=article['url'],
                    summary=article['summary'],
                    source=article['source']
                )
        
        logger.info(f"Updated news cache for {len(interests)} interests")
        
    except Exception as e:
        logger.error(f"Error updating news cache: {e}")

@bot.event
async def on_command_error(ctx, error):
    """Handle command errors"""
    if isinstance(error, commands.CommandNotFound):
        await ctx.send("❌ Command not found. Use `!help_news` to see available commands.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("❌ Missing required argument. Use `!help_news` for command usage.")
    else:
        logger.error(f"Command error: {error}")
        await ctx.send("❌ An error occurred while processing your command.")

# Graceful shutdown
@bot.event
async def on_disconnect():
    """Handle bot disconnect"""
    await scraper.close_session()

if __name__ == "__main__":
    if not BOT_TOKEN:
        logger.error("Please set the DISCORD_BOT_TOKEN environment variable")
        exit(1)
    
    try:
        bot.run(BOT_TOKEN)
    except KeyboardInterrupt:
        logger.info("Bot stopped by user")
    except Exception as e:
        logger.error(f"Error in !news command: {e}", exc_info=True)
    finally:
        # Cleanup
        asyncio.run(scraper.close_session())