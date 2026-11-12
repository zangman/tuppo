// Suppress the punycode deprecation warning from puppeteer/whatsapp-web.js deps
process.env.NO_DEPRECATION = 'punycode';

const { Client, LocalAuth } = require('whatsapp-web.js');
const qrcode = require('qrcode-terminal');
const sqlite3 = require('sqlite3').verbose();
const path = require('path');
const fs = require('fs');
const express = require('express');
const axios = require('axios');
const yaml = require('js-yaml');

const app = express();
app.use(express.json());
const PORT = 3000;

// Configuration
const DB_PATH = path.join(__dirname, '../whatsapp.db');
const AGENT_WEBHOOK_URL = 'http://localhost:5000/webhook';
const CONFIG_PATH = path.join(__dirname, '../config.yaml');

function loadConfig() {
    try {
        return yaml.load(fs.readFileSync(CONFIG_PATH, 'utf8'));
    } catch (e) {
        return { owner: {}, whatsapp: { autoresponder: {} } };
    }
}

// Load owner WhatsApp ID for mention detection
let ownerWhatsAppId = null;
try {
    const cfg = loadConfig();
    ownerWhatsAppId = cfg.owner?.whatsapp_id;
} catch (e) {
    console.warn('Could not load owner_whatsapp_id from config:', e.message);
}

// API Endpoints
app.post('/send-message', async (req, res) => {
    const { chatId, text, mark_unread } = req.body;
    if (!chatId || !text) {
        return res.status(400).json({ error: 'Missing chatId or text' });
    }
    try {
        await client.sendMessage(chatId, text);

        // Mark chat as unread only when explicitly requested (autoresponder responses)
        if (mark_unread) {
            try {
                const chat = await client.getChatById(chatId);
                if (chat && !chat.isGroup) {
                    await chat.markUnread();
                }
            } catch (e) {
                console.error(`Error marking chat as unread: ${e.message}`);
            }
        }

        res.json({ success: true, message: 'Message sent successfully' });
    } catch (e) {
        console.error('Error sending message:', e);
        res.status(500).json({ error: 'Failed to send message', details: e.message });
    }
});

app.post('/take-message', (req, res) => {
    const { sender_name, sender_id, chat_name, chat_id, message_text } = req.body;
    if (!sender_name || !message_text) {
        return res.status(400).json({ error: 'Missing sender_name or message_text' });
    }
    // Look up display name from contacts table
    const cleanId = sender_id.replace('@c.us', '').replace('@lid', '');
    db.get("SELECT display_name FROM contacts WHERE chat_id = ? OR chat_id = ?", [sender_id, cleanId], (err, row) => {
        const displayName = row ? row.display_name : sender_name;
        const stmt = db.prepare(`INSERT INTO messages_for_owner (sender_name, sender_id, chat_name, chat_id, message_text)
            VALUES (?, ?, ?, ?, ?)`);
        stmt.run(displayName, sender_id, chat_name || 'Private Chat', chat_id, message_text, function(err) {
            if (err) {
                console.error('Error inserting message for owner:', err.message);
                res.status(500).json({ error: 'Failed to save message', details: err.message });
            } else {
                console.log(`Saved message for owner from ${displayName}: ${message_text.substring(0, 50)}...`);
                res.json({ success: true, id: this.lastID });
            }
        });
        stmt.finalize();
    });
});

app.listen(PORT, () => {
    console.log(`WhatsApp API Server listening on port ${PORT}`);
});

// Initialize Database
const db = new sqlite3.Database(DB_PATH, (err) => {
    if (err) {
        console.error('Error opening database:', err.message);
    } else {
        console.log('Connected to the SQLite database.');
        db.serialize(() => {
            db.run(`CREATE TABLE IF NOT EXISTS whatsapp_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT UNIQUE,
                group_id TEXT,
                group_name TEXT,
                sender TEXT,
                text TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )`, (err) => {
                if (err) console.error('Error creating messages table:', err.message);
            });

            db.run(`CREATE TABLE IF NOT EXISTS chat_status (
                chat_id TEXT PRIMARY KEY,
                last_read_timestamp DATETIME
            )`, (err) => {
                if (err) console.error('Error creating chat_status table:', err.message);
            });

            db.run(`CREATE TABLE IF NOT EXISTS contacts (
                chat_id TEXT PRIMARY KEY,
                display_name TEXT,
                last_seen DATETIME DEFAULT CURRENT_TIMESTAMP
            )`, (err) => {
                if (err) console.error('Error creating contacts table:', err.message);
            });

            db.run(`CREATE TABLE IF NOT EXISTS whatsapp_proposals (
                proposal_id TEXT PRIMARY KEY,
                chat_id TEXT,
                recipient_name TEXT,
                message_text TEXT,
                status TEXT DEFAULT 'pending'
            )`, (err) => {
                if (err) console.error('Error creating whatsapp_proposals table:', err.message);
            });

            db.run(`CREATE TABLE IF NOT EXISTS messages_for_owner (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_name TEXT,
                sender_id TEXT,
                chat_name TEXT,
                chat_id TEXT,
                message_text TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                read_status TEXT DEFAULT 'unread'
            )`, (err) => {
                if (err) console.error('Error creating messages_for_owner table:', err.message);
            });

            db.run(`CREATE TABLE IF NOT EXISTS drive_deletion_proposals (
                proposal_id TEXT PRIMARY KEY,
                file_id TEXT,
                file_name TEXT,
                file_mime TEXT,
                status TEXT DEFAULT 'pending',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )`, (err) => {
                if (err) console.error('Error creating drive_deletion_proposals table:', err.message);
            });
        });
    }
});

// Initialize WhatsApp Client
// We use LocalAuth to persist the session so you don't have to scan the QR every time
const client = new Client({
    authStrategy: new LocalAuth(),
    puppeteer: {
        headless: true,
        args: ['--no-sandbox', '--disable-setuid-sandbox']
    }
});

// Generate QR Code for authentication
client.on('qr', (qr) => {
    console.log('Scan the QR code below with your WhatsApp app:');
    qrcode.generate(qr, { small: true });
});

// Client ready
client.on('ready', () => {
    console.log('WhatsApp Client is ready and authenticated!');
    // Wait for WA Web to finish initializing before the first sync — running
    // at 'ready' races the bridge init and fails with 'r'.
    setTimeout(syncContactNames, 120000);
});

// Look up a chat's display name from the contacts table. Used as a fallback
// when resolving the Chat object fails, so messages are still logged under
// the correct name.
function getContactName(chatId) {
    return new Promise((resolve) => {
        db.get('SELECT display_name FROM contacts WHERE chat_id = ?', [chatId], (err, row) => {
            if (err) {
                console.error(`Error looking up contact name for ${chatId}: ${err.message}`);
                resolve(null);
            } else {
                resolve(row && row.display_name ? row.display_name : null);
            }
        });
    });
}

// Persist a known display name into the contacts table. Placeholder names
// ('Unknown Chat') are rejected so they can never create or overwrite a
// contact row — otherwise the getContactName() fallback above would return
// 'Unknown Chat' forever for that chat, and name → ID searches (which read
// this table) would never match it.
function upsertContactName(chatId, name) {
    if (!chatId || !name || name === 'Unknown Chat') return;
    const stmt = db.prepare(`INSERT INTO contacts (chat_id, display_name, last_seen)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(chat_id) DO UPDATE SET display_name = excluded.display_name, last_seen = CURRENT_TIMESTAMP`);
    stmt.run(chatId, name);
    stmt.finalize();
}

// Bulk-enrich the contacts table from what WA Web already holds in memory:
// the chat list (groups, channels, active private chats) and the phone's
// synced contact directory. Both are pure in-memory reads — no requests are
// made to WhatsApp's servers, so this cannot trigger rate limits. (Note:
// client.getChats() is NOT purely in-memory — it refreshes group metadata
// server-side for every group — so we read the collection directly.)
// Scheduled from the 'ready' handler: once, at +120s.
let syncingContacts = false;

async function syncContactNames() {
    if (syncingContacts) return;
    syncingContacts = true;
    let chatCount = 0;
    let contactCount = 0;
    try {
        // Read titles straight from the in-memory chat collection. The chat
        // list may still be loading on the run; chats that appear later get
        // named by the per-message path instead.
        const chats = await client.pupPage.evaluate(() => {
            const chats = window.require('WAWebCollections').Chat.getModelsArray();
            return chats.map((c) => ({
                id: c && c.id && c.id._serialized ? c.id._serialized : null,
                name: c && c.formattedTitle ? c.formattedTitle : null,
            }));
        });
        for (const c of chats) {
            if (c.id && c.name) {
                upsertContactName(c.id, c.name);
                chatCount++;
            }
        }
    } catch (e) {
        console.error(`syncContactNames: chat read failed: ${e.message || e}`);
    }
    try {
        const contacts = await client.getContacts();
        for (const c of contacts) {
            const name = c && (c.name || c.pushname);
            if (c && c.id && name) {
                upsertContactName(c.id._serialized, name);
                contactCount++;
            }
        }
    } catch (e) {
        console.error(`syncContactNames: getContacts failed: ${e.message || e}`);
    }
    syncingContacts = false;
    console.log(`Contact sync complete: ${chatCount} chats, ${contactCount} contacts`);
}

// Media attachments are saved here (a 'media' folder next to this file)
const MEDIA_DIR = path.join(__dirname, 'media');

// Fallback extensions for media types that don't carry a filename (images, video, audio, stickers)
const MIME_EXTENSIONS = {
    'image/jpeg': 'jpg',
    'image/png': 'png',
    'image/webp': 'webp',
    'image/gif': 'gif',
    'video/mp4': 'mp4',
    'video/3gpp': '3gp',
    'audio/ogg': 'ogg',
    'audio/mpeg': 'mp3',
    'application/pdf': 'pdf',
    'application/zip': 'zip',
    'text/plain': 'txt',
};

// Download a message's media (image, document, audio, video, sticker, ...) to
// MEDIA_DIR. Returns the saved file path, or null if the media is unavailable
// (e.g. expired on WhatsApp's side) or the download fails. Never throws.
async function saveMessageMedia(msg) {
    try {
        const media = await msg.downloadMedia();
        if (!media) {
            console.warn(`Media for ${msg.id._serialized} could not be downloaded (expired or unavailable)`);
            return null;
        }

        fs.mkdirSync(MEDIA_DIR, { recursive: true });

        // Keep the original name for documents; derive one from the mimetype otherwise.
        let name = media.filename ? path.basename(media.filename) : 'media';
        if (!path.extname(name)) {
            const ext = (media.mimetype && MIME_EXTENSIONS[media.mimetype]) || 'bin';
            name += `.${ext}`;
        }
        // Prefix with the (sanitized) message ID so the file maps back to the DB row
        const safeId = msg.id._serialized.replace(/[:\\]/g, '-');
        const filePath = path.join(MEDIA_DIR, `${safeId}-${name}`);
        fs.writeFileSync(filePath, Buffer.from(media.data, 'base64'));
        console.log(`Saved ${media.mimetype} attachment: ${filePath}`);
        return filePath;
    } catch (e) {
        console.error(`Media download failed for ${msg.id._serialized}: ${e.message}`);
        return null;
    }
}

// Message Listener
client.on('message_create', async (msg) => {
    try {
        // If it's a reaction, skip it completely to avoid cluttering the DB
        if (msg.type === 'reaction') {
            return;
        }

        // Resolve the text content
        let textContent = msg.body ? msg.body.trim() : '';
        
        // If the body is empty but there is media, log the type of media
        if (!textContent && msg.hasMedia) {
            textContent = `[Media: ${msg.type || 'Attachment'}]`;
        }

        // If it's still empty, it's a system message, ciphertext, or junk - skip it!
        if (!textContent) {
            return;
        }

        // Download any attached media to the media folder (runs before the
        // slow chat resolution below; failures never block the DB insert)
        if (msg.hasMedia) {
            await saveMessageMedia(msg);
        }

        // Derive the chat ID straight from the message. This always works and
        // lets us keep logging even when Chat object resolution fails below.
        const chatId = msg.fromMe ? (msg.to || msg.from) : (msg.from || msg.to);
        if (!chatId) {
            console.warn(`Message ${msg.id._serialized} has no chat ID, skipping`);
            return;
        }
        const isGroup = chatId.endsWith('@g.us');
        const isStatus = chatId === 'status@broadcast';
        const chatType = isGroup ? 'Group' : 'Private';

        // Resolving the Chat object can throw: since a mid-July WA Web page
        // update, WAWebFindChatAction.findOrCreateLatestChat() rejects with an
        // 'r' error for chats not present in the in-memory chat store. That
        // used to silently drop EVERY group/private message (only status
        // broadcasts survived, because that chat is always in the store).
        // Never let a chat resolution failure block the DB insert.
        let chat = null;
        try {
            chat = await msg.getChat();
        } catch (e) {
            console.error(`getChat() failed for ${chatId}: ${e.message || e}`);
        }
        if (!chat) {
            // One retry — the in-memory chat store may catch up a moment later.
            await new Promise((resolve) => setTimeout(resolve, 1500));
            try {
                chat = await msg.getChat();
            } catch (e) {
                console.error(`getChat() retry failed for ${chatId}: ${e.message || e}`);
            }
        }

        const groupId = chat && chat.id ? chat.id._serialized : chatId;
        let groupName = chat && chat.name ? chat.name : null;

        // For individual chats, the Contact collection is a more reliable
        // name source than the Chat store: it works when msg.getChat() fails
        // ('r' error) and upgrades phone-number titles to saved display
        // names. Pure in-memory lookup; only runs on the failure path.
        const isIndividual = /@(c\.us|lid)$/.test(chatId);
        const looksLikePhone = (s) => /^\+?[\d\s().-]{7,}$/.test(s.trim());
        if (!isGroup && !isStatus && isIndividual &&
            (!groupName || looksLikePhone(groupName))) {
            try {
                const contact = await client.getContactById(chatId);
                const contactName = contact && (contact.name || contact.pushname);
                if (contactName) {
                    groupName = contact.name ? contact.name : contactName;
                }
            } catch (e) {
                console.error(`getContactById() failed for ${chatId}: ${e.message || e}`);
            }
        }

        if (!groupName) {
            groupName = await getContactName(groupId);
        }
        if (!groupName) {
            groupName = 'Unknown Chat';
        }

        const messageData = {
            message_id: msg.id._serialized,
            group_id: groupId,
            group_name: groupName,
            sender: msg.author || msg.from,
            text: textContent,
        };

        // Push to Python Agent if it's a private chat (never for status updates)
        if (!isGroup && !isStatus) {
            axios.post(AGENT_WEBHOOK_URL, {
                chatId: groupId,
                sender: messageData.sender,
                text: textContent,
                messageId: messageData.message_id
            }).catch(err => {
                console.error(`Agent webhook error: ${err.message}`);
            });
        }
        // For group chats: check if the owner is @mentioned or replied to
        else if (isGroup && ownerWhatsAppId && !msg.fromMe) {
            const config = loadConfig();

            // Check if this group is in the allowed list
            const allowedGroups = config.whatsapp?.autoresponder?.allowed_groups || [];
            if (allowedGroups.includes(groupId)) {
                try {
                    let shouldRespond = false;

                    // Check @mentions
                    const mentions = await msg.getMentions();
                    const ownerMentioned = mentions.some(m => m.id.user === ownerWhatsAppId);
                    if (ownerMentioned) {
                        shouldRespond = true;
                    }

                    // Check if replying to the owner's message
                    if (!shouldRespond && msg.hasQuotedMsg) {
                        try {
                            const quotedMsg = await msg.getQuotedMessage();
                            const quotedSender = quotedMsg.from || (quotedMsg.sender && quotedMsg.sender.user);
                            if (quotedSender === ownerWhatsAppId + '@c.us' || quotedSender === ownerWhatsAppId) {
                                shouldRespond = true;
                            }
                        } catch (e) {
                            // quoted message may have been deleted
                        }
                    }

                    if (shouldRespond) {
                        console.log(`Owner mentioned/replied in group ${messageData.group_name} by ${messageData.sender}`);
                        axios.post(AGENT_WEBHOOK_URL, {
                            chatId: groupId,
                            sender: messageData.sender,
                            text: textContent,
                            messageId: messageData.message_id,
                            isGroup: true,
                            groupName: messageData.group_name
                        }).catch(err => {
                            console.error(`Agent webhook error (group): ${err.message}`);
                        });
                    }
                } catch (e) {
                    console.error(`Error checking mentions in group: ${e.message}`);
                }
            }
        }

        // Upsert contact into contacts table for name → ID resolution.
        // Placeholder names ('Unknown Chat') are skipped — see
        // upsertContactName().
        upsertContactName(messageData.group_id, messageData.group_name);

        const stmt = db.prepare(`INSERT OR IGNORE INTO whatsapp_messages 
            (message_id, group_id, group_name, sender, text) VALUES (?, ?, ?, ?, ?)`);
        
        stmt.run(
            messageData.message_id, 
            messageData.group_id, 
            messageData.group_name,
            messageData.sender, 
            messageData.text, 
            function(err) {
                if (err) {
                    console.error('Error inserting message:', err.message);
                } else {
                    console.log(`Successfully logged ${chatType} message from ${messageData.sender} in ${messageData.group_name}: ${messageData.text.substring(0, 30)}...`);
                }
            }
        );
        stmt.finalize();
    } catch (e) {
        // Log the FULL error. (An earlier version treated 'r' errors as
        // harmless and skipped the message — that silently dropped every
        // group/private message for weeks.)
        console.error('Error processing message:', e);
    }
});

client.initialize();
