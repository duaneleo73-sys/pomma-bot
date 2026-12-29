"""Wispbyte entry point. The bot implementation lives in bot.py."""

from bot import TOKEN, client


if __name__ == "__main__":
    client.run(TOKEN)
