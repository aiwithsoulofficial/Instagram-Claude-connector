# Instagram connector for Claude

Connect your Instagram business account to Claude. Once it's set up, you can ask Claude about your Instagram in a normal chat: which comments still need a reply, how last week's posts did, what people are asking in your DMs. Claude can draft replies and get posts ready, and nothing goes out until you say yes.

It runs on your own accounts (your Meta app, your Render server, your Claude), so your data stays yours. It uses Meta's official Instagram API.

A free template from [AI with Soul](https://aiwithsoul.com.au). The easiest way to set it up is the guide at [aiwithsoul.com.au/instagram-for-claude](https://aiwithsoul.com.au/instagram-for-claude), which gives you one prompt for Claude Code that walks you through every step.

## What Claude can do with it

| Tool | What it does |
|---|---|
| `check_connection` | Confirms it works, shows which Page and Instagram account it's on, and whether replies and posting are switched on |
| `get_profile` | Bio, website, follower, following and post counts |
| `get_account_insights` | Reach, accounts engaged, interactions, profile views, website taps, follows and unfollows over 1 to 30 days |
| `get_recent_posts` | Latest posts and reels with captions, links, likes and comment counts |
| `get_post_insights` | Views, reach, likes, comments, shares and saves for one post |
| `get_post_comments` | Comments on one post, with their replies |
| `find_unanswered_comments` | Comments on your recent posts that you haven't replied to yet |
| `reply_to_comment` | Public reply to a comment (only if `ALLOW_SENDING` is `true`) |
| `list_dm_conversations` | Recent DM threads with the latest messages |
| `get_dm_conversation` | One DM thread |
| `send_dm_reply` | DM reply, within Instagram's 24-hour window (only if `ALLOW_SENDING` is `true`) |
| `prepare_post` | Gets an image, reel or carousel ready from public https links. Nothing is visible yet |
| `check_post_ready` | Whether a prepared post, especially a video, has finished processing |
| `publish_post` | Puts a prepared post live (only if `ALLOW_PUBLISHING` is `true`) |

## Settings (environment variables in Render)

| Name | What it is |
|---|---|
| `IG_ACCESS_TOKEN` | Page access token for the Facebook Page linked to your Instagram. Required |
| `MCP_SECRET` | The password inside your connector address. Render makes one for you. Required |
| `ALLOW_SENDING` | `false` to start. Set to `true` to let Claude send comment and DM replies |
| `ALLOW_PUBLISHING` | `false` to start. Set to `true` to let Claude publish prepared posts |
| `IG_USER_ID` | Optional. Your Instagram account ID. Found automatically from the token if you leave it out |

## Setup in short

1. Instagram professional account (Business or Creator), linked to a Facebook Page.
2. Create a Meta developer app (type *Business*). In the Graph API Explorer, generate a user token with these permissions: `pages_show_list`, `pages_read_engagement`, `pages_manage_metadata`, `business_management`, `instagram_basic`, `instagram_manage_insights`, `instagram_manage_comments`, `instagram_manage_messages`, `instagram_content_publish`. Then run `me/accounts?fields=name,access_token` and copy your Page's `access_token`.
3. Copy this repo to your GitHub (*Use this template*).
4. In Render: *New*, *Blueprint*, pick your repo. Paste the Page token as `IG_ACCESS_TOKEN`. Use the Starter plan (the free plan sleeps and Claude times out).
5. Your connector address is `https://<your-service>.onrender.com/<MCP_SECRET>/mcp`. Find `MCP_SECRET` in Render under *Environment*.
6. In Claude: *Settings*, *Connectors*, *Add custom connector*, paste the address. Set `reply_to_comment`, `send_dm_reply` and `publish_post` to *Needs approval*.

## Good to know

- Your connector address is a password. Anyone with it can read your Instagram. If it leaks, change `MCP_SECRET` in Render and update the connector in Claude.
- Meta asks you to log in again about every 90 days. When `check_connection` reports an expired token, make a new Page token and update `IG_ACCESS_TOKEN`.
- DMs from the public need Meta App Review for `instagram_manage_messages`. Until then, DMs only show people with a role on your Meta app. Comments, posts and insights work from day one.
- The token travels in a request header, never in a URL, and is removed from every error message. The server doesn't keep access logs, because the address contains your password.

## Licence

MIT. Built by AI with Soul.
