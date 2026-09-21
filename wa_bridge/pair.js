const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    Browsers,
    fetchLatestWaWebVersion,
    makeCacheableSignalKeyStore
} = require('@whiskeysockets/baileys');
const pino = require('pino');
const fs = require('fs');
const path = require('path');
const readline = require('readline');

const AUTH_DIR = path.join(__dirname, 'auth_info_baileys');
const logger = pino({ level: 'silent' });

function ask(query) {
    const rl = readline.createInterface({
        input: process.stdin,
        output: process.stdout
    });
    return new Promise(resolve => rl.question(query, ans => {
        rl.close();
        resolve(ans.trim());
    }));
}

async function main() {
    console.log('🌸 ======================================================');
    console.log('       MAHIRU ASSISTANT — PAIRING CODE WHATSAPP          ');
    console.log('======================================================');

    let phone = process.argv[2];
    if (!phone) {
        phone = await ask('\n📱 Masukkan nomor WhatsApp BOT kamu (contoh: 085183250750): ');
    }

    let cleanPhone = phone.replace(/[^0-9]/g, '');
    if (cleanPhone.startsWith('0')) {
        cleanPhone = '62' + cleanPhone.slice(1);
    }

    if (!cleanPhone || cleanPhone.length < 10) {
        console.error('❌ Nomor HP tidak valid!');
        process.exit(1);
    }

    // 1. Bersihkan sesi lama yang korup agar fresh pairing
    if (fs.existsSync(AUTH_DIR)) {
        try {
            fs.rmSync(AUTH_DIR, { recursive: true, force: true });
        } catch (e) {}
    }
    fs.mkdirSync(AUTH_DIR, { recursive: true });

    // 2. Fetch live current WhatsApp Web version directly from WhatsApp servers
    console.log('⏳ Menghubungi server resmi WhatsApp untuk versi protokol terbaru...');
    let version = [2, 3000, 1047439582];
    try {
        const vInfo = await fetchLatestWaWebVersion();
        if (vInfo && vInfo.version) {
            version = vInfo.version;
            console.log(`✅ Protokol WhatsApp Web terverifikasi: v${version.join('.')}`);
        }
    } catch (e) {
        console.log(`ℹ️ Menggunakan versi fallback WhatsApp: v${version.join('.')}`);
    }

    const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
    let codeRequested = false;

    async function start() {
        const sock = makeWASocket({
            version,
            auth: {
                creds: state.creds,
                keys: makeCacheableSignalKeyStore(state.keys, logger)
            },
            printQRInTerminal: false,
            logger,
            browser: Browsers.macOS('Safari'),
            syncFullHistory: false,
            markOnlineOnConnect: true,
            connectTimeoutMs: 60000,
            defaultQueryTimeoutMs: 0
        });

        sock.ev.process(async (events) => {
            if (events['creds.update']) {
                await saveCreds();
            }

            if (events['connection.update']) {
                const { connection, lastDisconnect } = events['connection.update'];

                // Request pairing code sekali saja sebelum login
                if (!state.creds.registered && !codeRequested) {
                    codeRequested = true;
                    setTimeout(async () => {
                        try {
                            const code = await sock.requestPairingCode(cleanPhone);
                            const formattedCode = code.match(/.{1,4}/g)?.join('-') || code;
                            console.log('\n🌸 ======================================================');
                            console.log(`🌸 KODE PAIRING WHATSAPP KAMU:`);
                            console.log(`\n       👉  \x1b[1;32m${formattedCode}\x1b[0m  👈\n`);
                            console.log('🌸 ======================================================');
                            console.log('Langkah di WhatsApp (Nomor Bot):');
                            console.log('1. Buka WhatsApp > Titik Tiga (kanan atas) > Perangkat Tertaut');
                            console.log('2. Tekan "Tautkan Perangkat"');
                            console.log('3. Tekan "Tautkan dengan nomor telepon saja" di bawah layar');
                            console.log(`4. Masukkan kode: ${formattedCode}`);
                            console.log('======================================================');
                            console.log('⏳ Menunggu kamu memasukkan kode di WhatsApp (jangan ditutup)...\n');
                        } catch (e) {
                            console.error('❌ Gagal meminta kode pairing:', e.message || e);
                        }
                    }, 3000);
                }

                if (connection === 'close') {
                    const statusCode = lastDisconnect?.error?.output?.statusCode;
                    
                    if (statusCode === DisconnectReason.loggedOut) {
                        console.log('❌ Sesi di-logout atau ditolak oleh WhatsApp. Silakan coba lagi.');
                        process.exit(1);
                    } else {
                        // Sinyal 515 (restartRequired) adalah sinyal normal pergantian kunci baru WhatsApp
                        console.log(`[Handshake] Kunci enkripsi diterima, menghubungkan sesi baru...`);
                        setTimeout(start, 1200);
                    }
                } else if (connection === 'open') {
                    console.log('\n🌸 ======================================================');
                    console.log(`✅ BERHASIL TERHUBUNG DENGAN WHATSAPP!`);
                    console.log(`   Akun Bot: ${sock.user?.id || cleanPhone}`);
                    console.log('   Sesi login tersimpan aman.');
                    console.log('======================================================\n');
                    console.log('🌸 Mahiru siap digunakan! Kamu sekarang bisa ketik: mahiru\n');
                    setTimeout(() => process.exit(0), 1500);
                }
            }
        });
    }

    start();
}

main().catch(console.error);
