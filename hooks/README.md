# Claude Code Hooks for tg-cli

Hook scripts that integrate tg-cli with Claude Code.

## notify-complete.sh

Sends a Telegram notification when Claude Code completes a task. The message includes the timestamp, hostname, and working directory.

### Setup

1. Ensure `tg-cli` is installed and authenticated (`tg-cli auth`).
2. Set a default chat in your config:
   ```bash
   tg-cli config set default_chat @your_username
   ```
   Or set the `TG_CLI_CHAT` environment variable.

3. Register the hook in `.claude/settings.json`:
   ```json
   {
     "hooks": {
       "PostToolUse": [
         {
           "matcher": "Stop",
           "hooks": [
             {
               "type": "command",
               "command": "/path/to/telegram-message/hooks/notify-complete.sh"
             }
           ]
         }
       ]
     }
   }
   ```

   Replace `/path/to/telegram-message` with the actual path to this repository.

### Usage

The script can also be run manually:

```bash
./hooks/notify-complete.sh              # Default "Task completed" message
./hooks/notify-complete.sh "Build done" # Custom message
```

The script always exits 0 and runs tg-cli in the background, so it never blocks Claude Code.

## listen-reply.sh

Sends a Telegram notification and then waits for a single reply message. The reply text is printed to stdout so Claude Code can consume it as user input.

### Setup

1. Ensure `tg-cli` is installed and authenticated (`tg-cli auth`).
2. Set a default chat in your config:
   ```bash
   tg-cli config set default_chat @your_username
   ```
   Or set the `TG_CLI_CHAT` environment variable.

3. Register the hook in `.claude/settings.json`:
   ```json
   {
     "hooks": {
       "PostToolUse": [
         {
           "matcher": "Stop",
           "hooks": [
             {
               "type": "command",
               "command": "/path/to/telegram-message/hooks/listen-reply.sh"
             }
           ]
         }
       ]
     }
   }
   ```

   Replace `/path/to/telegram-message` with the actual path to this repository.

### Configuration

| Environment Variable     | Default | Description                          |
|--------------------------|---------|--------------------------------------|
| `TG_CLI_REPLY_TIMEOUT`   | `300`   | Seconds to wait for a reply (5 min)  |

### Usage

The script can also be run manually:

```bash
./hooks/listen-reply.sh                       # Default "Waiting for your reply" message
./hooks/listen-reply.sh "Review needed"       # Custom notification message
TG_CLI_REPLY_TIMEOUT=60 ./hooks/listen-reply.sh  # Wait only 60 seconds
```

The script always exits 0. If no reply is received within the timeout, it exits with no output.
