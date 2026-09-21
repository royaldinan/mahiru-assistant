const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    Browsers,
    fetchLatestWaWebVersion,
    makeCacheableSignalKeyStore
} = require('@whiskeysockets/baileys');
const pino = require('pino');
const QRCode = require('qrcode');
const qrcodeTerminal = require('qrcode-terminal');
const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

const AUTH_DIR = path.join(__dirname, 'auth_info_baileys');
const DESKTOP_QR = path.join('C:\\Users\\User\\Desktop', 'SCAN_WA_MAHIRU.png');
const ASSETS_DIR = path.join(__dirname, '..', 'frontend', 'assets');
const logger = pino({ level: 'silent' });

let isFirstRun = true;

async function run() {
    if (isFirstRun) {
        console.log('🌸 ======================================================');
        console.log('       MAHIRU ASSISTANT — SCAN QR WHATSAPP LAPTOP        ');
        console.log('======================================================');

        // Bersihkan sesi lama hanya di awal jalan
        if (fs.existsSync(AUTH_DIR)) {
            try { fs.rmSync(AUTH_DIR, { recursive: true, force: true }); } catch (e) {}
        }
        fs.mkdirSync(AUTH_DIR, { recursive: true });
        isFirstRun = false;
    }

    let version = [2, 3000, 1047439582];
    try {
        const vInfo = await fetchLatestWaWebVersion();
        if (vInfo && vInfo.version) version = vInfo.version;
    } catch (e) {}

    const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);

    const sock = makeWASocket({
        version,
        auth: {
            creds: state.creds,
            keys: makeCacheableSignalKeyStore(state.keys, logger)
        },
        printQRInTerminal: false,
        logger,
        browser: Browsers.windows('Desktop'),
        syncFullHistory: false,
        markOnlineOnConnect: true,
        connectTimeoutMs: 60000,
        defaultQueryTimeoutMs: 0
    });

    sock.ev.on('creds.update', saveCreds);

    sock.ev.on('connection.update', async (update) => {
        const { connection, lastDisconnect, qr } = update;

        if (qr) {
            console.log('\n======================================================');
            console.log('🌸 KODE QR WHATSAPP BERHASIL DIBUAT!');
            console.log('   Gambar QR otomatis terbuka di layar laptop kamu.');
            console.log('======================================================\n');
            
            try {
                await QRCode.toFile(DESKTOP_QR, qr, { width: 500, margin: 2 });
                console.log(`✅ Gambar QR tersimpan di: ${DESKTOP_QR}`);
                // Buka gambar di viewer bawaan Windows
                execSync(`cmd /c start "" "${DESKTOP_QR}"`);
            } catch (err) {
                console.error('Gagal membuat gambar QR:', err);
            }

            // Tampilkan juga di terminal
            qrcodeTerminal.generate(qr, { small: true });
            console.log('\n👉 Buka WA Bot di HP > Perangkat Tertaut > Scan QR di Layar!');
        }

        if (connection === 'close') {
            const statusCode = lastDisconnect?.error?.output?.statusCode;
            if (statusCode === DisconnectReason.loggedOut) {
                console.log('❌ Sesi di-logout atau ditolak oleh WhatsApp.');
                process.exit(1);
            } else {
                console.log(`[Handshake] Menyambungkan kembali (status: ${statusCode})...`);
                setTimeout(run, 1500);
            }
        } else if (connection === 'open') {
            console.log('\n🌸 ======================================================');
            console.log('✅ 100% BERHASIL TERHUBUNG DENGAN WHATSAPP!');
            console.log(`   Akun Bot: ${sock.user?.id || 'Connected'}`);
            console.log('======================================================\n');

            // Hapus file QR dari desktop
            if (fs.existsSync(DESKTOP_QR)) {
                try { fs.unlinkSync(DESKTOP_QR); } catch (e) {}
            }

            // Tunggu 2 detik agar seluruh creds tertulis sempurna ke disk
            await new Promise(r => setTimeout(r, 2000));
            await saveCreds();

            // Kemas auth_info_baileys menjadi wa_auth.zip di folder assets
            const zipOut = path.join(ASSETS_DIR, 'wa_auth.zip').replace(/\\/g, '/');
            const authDirUnix = AUTH_DIR.replace(/\\/g, '/');
            const pyScript = `import os, zipfile\nauth = r'${authDirUnix}'\nout = r'${zipOut}'\nwith zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:\n    for f in os.listdir(auth):\n        fp = os.path.join(auth, f)\n        if os.path.isfile(fp):\n            z.write(fp, os.path.join('auth_info_baileys', f))\nprint('WA Auth zip created, size:', os.path.getsize(out))\n`;
            try {
                fs.writeFileSync(path.join(ASSETS_DIR, 'make_zip.py'), pyScript);
                execSync(`python "${path.join(ASSETS_DIR, 'make_zip.py')}"`);
                fs.unlinkSync(path.join(ASSETS_DIR, 'make_zip.py'));
            } catch (err) {
                console.error('Gagal membuat zip auth:', err);
            }

            console.log('🌸 Sesi login WhatsApp berhasil dikemas ke wa_auth.zip!');
            console.log('🌸 Mematikan sesi laptop agar tidak rebutan/conflict dengan HP...');
            try { sock.end(undefined); } catch (e) {}
            setTimeout(() => {
                process.exit(0);
            }, 1000);
        }
    });
}

run().catch(console.error);
