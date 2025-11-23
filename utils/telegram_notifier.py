"""Telegram notification utilities.

This module provides centralized Telegram Bot API functionality for sending
notifications. It handles message splitting, HTML escaping, credential management,
and error handling.

All Telegram functionality in the codebase should use this module to ensure
consistency and reduce duplication.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional, Tuple

try:
    import requests
except ImportError:
    requests = None  # type: ignore


# Telegram API constants
TELEGRAM_API_URL = "https://api.telegram.org/bot{bot_token}/sendMessage"
MAX_MESSAGE_LENGTH = 4096
MESSAGE_BUFFER = 100  # Leave buffer when splitting messages


def get_credentials() -> Tuple[Optional[str], Optional[str]]:
    """Get Telegram credentials from environment variables.
    
    Returns:
        Tuple of (bot_token, chat_id). Either or both may be None if not set.
    """
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    return bot_token, chat_id


def escape_html(text: str) -> str:
    """Escape HTML special characters for safe Telegram HTML formatting.
    
    Escapes HTML special characters (&, <, >) to prevent HTML injection
    and ensure proper rendering in Telegram messages. Must escape &
    first to avoid double-escaping.
    
    Args:
        text: Text to escape
        
    Returns:
        HTML-escaped text
    """
    if not text:
        return ""
    # Escape in correct order: & first, then < and >
    # This prevents double-escaping (e.g., &amp;lt; instead of &lt;)
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    return text


def split_message(message: str, max_length: int = MAX_MESSAGE_LENGTH, buffer: int = MESSAGE_BUFFER) -> list[str]:
    """Split a message into parts that fit within Telegram's message length limit.
    
    Attempts to split at line boundaries to preserve readability.
    
    Args:
        message: Message text to split
        max_length: Maximum length per message part (default: 4096)
        buffer: Buffer to leave when splitting (default: 100)
        
    Returns:
        List of message parts, each within the length limit
    """
    if len(message) <= max_length:
        return [message]
    
    parts = []
    current_part = []
    current_length = 0
    split_threshold = max_length - buffer
    
    for line in message.split('\n'):
        line_length = len(line) + 1  # +1 for newline
        if current_length + line_length > split_threshold:
            if current_part:
                parts.append('\n'.join(current_part))
            current_part = [line]
            current_length = line_length
        else:
            current_part.append(line)
            current_length += line_length
    
    if current_part:
        parts.append('\n'.join(current_part))
    
    return parts


def send_message(
    message: str,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
    verbose: bool = False,
) -> bool:
    """Send message via Telegram Bot API.
    
    Automatically splits long messages to fit within Telegram's 4096 character limit.
    Handles errors gracefully with detailed error reporting.
    
    Args:
        message: Message text (supports HTML formatting via parse_mode)
        bot_token: Telegram bot token. If None, reads from TELEGRAM_BOT_TOKEN env var
        chat_id: Telegram chat ID. If None, reads from TELEGRAM_CHAT_ID env var
        verbose: If True, prints progress messages for multi-part messages
        
    Returns:
        True if successful, False otherwise
        
    Raises:
        ImportError: If requests library is not installed
        ValueError: If bot_token or chat_id are not provided and not in environment
    """
    if requests is None:
        raise ImportError("requests library is required for Telegram notifications. Install with: pip install requests")
    
    # Get credentials if not provided
    if bot_token is None or chat_id is None:
        env_bot_token, env_chat_id = get_credentials()
        bot_token = bot_token or env_bot_token
        chat_id = chat_id or env_chat_id
    
    if not bot_token or not chat_id:
        raise ValueError(
            "Telegram credentials not provided. "
            "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID environment variables, "
            "or pass bot_token and chat_id as arguments."
        )
    
    url = TELEGRAM_API_URL.format(bot_token=bot_token)
    
    # Split message if too long
    parts = split_message(message)
    
    # Send each part
    for i, part in enumerate(parts):
        payload = {
            "chat_id": str(chat_id),  # Ensure chat_id is a string
            "text": part,
            "parse_mode": "HTML",  # Use HTML instead of Markdown (more forgiving)
        }
        
        try:
            response = requests.post(url, json=payload, timeout=30)
            response.raise_for_status()
            if verbose and len(parts) > 1:
                print(f"  Sent message part {i+1}/{len(parts)}")
        except requests.exceptions.HTTPError as e:
            # Get detailed error message from Telegram
            error_detail = "Unknown error"
            try:
                error_response = response.json()
                if "description" in error_response:
                    error_detail = error_response["description"]
                error_msg = f"Error sending Telegram message (part {i+1}/{len(parts)}): {e}"
                if verbose:
                    print(error_msg)
                    print(f"  Telegram API error: {error_detail}")
                    print(f"  Response: {error_response}")
                else:
                    print(error_msg)
                    print(f"  Telegram API error: {error_detail}")
            except Exception:
                error_msg = f"Error sending Telegram message (part {i+1}/{len(parts)}): {e}"
                if verbose:
                    print(error_msg)
                    print(f"  Response status: {response.status_code}")
                    print(f"  Response text: {response.text[:500]}")
                else:
                    print(error_msg)
            return False
        except Exception as e:
            error_msg = f"Error sending Telegram message (part {i+1}/{len(parts)}): {e}"
            if verbose:
                print(error_msg)
            else:
                print(error_msg)
            return False
    
    return True


def main() -> None:
    """Command-line interface for sending Telegram messages.
    
    Usage:
        python -m utils.telegram_notifier "Your message here"
        echo "Your message" | python -m utils.telegram_notifier
        
    Or with environment variables:
        export TELEGRAM_BOT_TOKEN="your_token"
        export TELEGRAM_CHAT_ID="your_chat_id"
        python -m utils.telegram_notifier "Your message here"
    """
    verbose = "--verbose" in sys.argv or "-v" in sys.argv
    
    # Check if message is provided as argument or via stdin
    if len(sys.argv) >= 2 and sys.argv[1] not in ["--verbose", "-v"]:
        # Message provided as command-line argument
        message = sys.argv[1]
    else:
        # Try to read from stdin
        if sys.stdin.isatty():
            # No stdin input available
            print("Usage: python -m utils.telegram_notifier <message>")
            print("   Or: echo 'message' | python -m utils.telegram_notifier")
            print("   Or: python -m utils.telegram_notifier <message> --verbose")
            sys.exit(1)
        message = sys.stdin.read()
    
    if not message or not message.strip():
        print("Error: Empty message provided")
        sys.exit(1)
    
    try:
        success = send_message(message, verbose=verbose)
        if success:
            print("Message sent to Telegram successfully")
            sys.exit(0)
        else:
            print("Failed to send message to Telegram")
            sys.exit(1)
    except ValueError as e:
        print(f"Error: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"Unexpected error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()

