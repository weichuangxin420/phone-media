package com.pmd.media;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Build;
import android.os.Looper;
import android.os.Process;
import android.util.Size;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Long-lived shell-UID MediaStore helper for Phone Media. */
public final class MediaHelper {
    private static final int MAX_LIST_LIMIT = 300;
    private static final int MAX_REVISION_LINES = 256;
    private static final int MAX_THUMBNAIL_BYTES = 512 * 1024;
    private static final long REVISION_TTL_MS = 250L;
    private static final String[] STANDARD_DIRS = {
        "/sdcard", "/sdcard/DCIM", "/sdcard/Pictures", "/sdcard/Movies",
        "/sdcard/Download", "/sdcard/Android/media"
    };
    private static final String[] ALBUM_ROOTS = {
        "/sdcard/DCIM", "/sdcard/Pictures", "/sdcard/Movies",
        "/sdcard/Download", "/sdcard/Android/media"
    };
    private static ContentResolver resolver;
    private static byte[] tokenBytes;
    private static final Object revisionLock = new Object();
    private static volatile String cachedRevision = "";
    private static volatile long lastRevisionAt = 0L;
    private static volatile Set<String> listDirs = Collections.emptySet();
    private static volatile String marketName = "";
    private static volatile String releaseVersion = "";

    public static void main(String[] args) throws Exception {
        if (Build.VERSION.SDK_INT < 31) {
            System.err.println("PMD_MEDIA_HELPER_UNSUPPORTED_API");
            System.exit(4);
        }
        BufferedReader stdin = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String token = stdin.readLine();
        if (token == null || token.isEmpty()) {
            System.err.println("token required on stdin");
            System.exit(2);
        }
        setToken(token.trim());
        Looper.prepareMainLooper();
        Object activityThread = null;
        try {
            activityThread = createActivityThread();
        } catch (Throwable ignored) {
        }
        if (activityThread != null) {
            setupConfigurationController(activityThread);
            setupAppInfo(activityThread);
        }
        Context context = resolveContext(activityThread);
        if (context == null) {
            System.err.println("PMD_MEDIA_HELPER_NO_CONTEXT");
            System.exit(3);
        }
        Context shell = new ShellContext(context);
        if (activityThread != null) {
            installApplicationContext(activityThread, shell);
        }
        resolver = shell.getContentResolver();
        loadDeviceProperties();
        ServerSocket server = new ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"));
        System.out.println("PMD_MEDIA_HELPER_READY pid=" + Process.myPid() + " port=" + server.getLocalPort());
        Thread stdinWatch = new Thread(() -> {
            try {
                while (stdin.read() >= 0) {
                    // Keep the transport open; EOF means the host side closed our adb shell.
                }
            } catch (Exception ignored) {
            }
            System.exit(0);
        });
        stdinWatch.setDaemon(true);
        stdinWatch.start();
        System.out.flush();
        ExecutorService pool = Executors.newCachedThreadPool(runnable -> {
            Thread worker = new Thread(runnable, "pmd-helper-http");
            worker.setDaemon(true);
            return worker;
        });
        while (true) {
            Socket socket = server.accept();
            pool.execute(() -> handle(socket));
        }
    }

    private static Object createActivityThread() throws Exception {
        Class<?> activityThreadClass = Class.forName("android.app.ActivityThread");
        java.lang.reflect.Constructor<?> constructor = activityThreadClass.getDeclaredConstructor();
        constructor.setAccessible(true);
        Object thread = constructor.newInstance();
        Field current = activityThreadClass.getDeclaredField("sCurrentActivityThread");
        current.setAccessible(true);
        current.set(null, thread);
        Field systemThread = activityThreadClass.getDeclaredField("mSystemThread");
        systemThread.setAccessible(true);
        systemThread.setBoolean(thread, true);
        return thread;
    }

    private static void setupConfigurationController(Object thread) {
        try {
            Class<?> controllerClass = Class.forName("android.app.ConfigurationController");
            Class<?> internalClass = Class.forName("android.app.ActivityThreadInternal");
            java.lang.reflect.Constructor<?> constructor = controllerClass.getDeclaredConstructor(internalClass);
            constructor.setAccessible(true);
            Object controller = constructor.newInstance(thread);
            Field field = Class.forName("android.app.ActivityThread").getDeclaredField("mConfigurationController");
            field.setAccessible(true);
            field.set(thread, controller);
        } catch (Throwable ignored) {
        }
    }

    private static void setupAppInfo(Object thread) {
        try {
            Class<?> activityThreadClass = Class.forName("android.app.ActivityThread");
            Class<?> bindDataClass = Class.forName("android.app.ActivityThread$AppBindData");
            java.lang.reflect.Constructor<?> constructor = bindDataClass.getDeclaredConstructor();
            constructor.setAccessible(true);
            Object bindData = constructor.newInstance();
            Class<?> appInfoClass = Class.forName("android.content.pm.ApplicationInfo");
            Object appInfo = appInfoClass.getDeclaredConstructor().newInstance();
            Field packageName = appInfoClass.getField("packageName");
            packageName.set(appInfo, "com.android.shell");
            Field appInfoField = bindDataClass.getDeclaredField("appInfo");
            appInfoField.setAccessible(true);
            appInfoField.set(bindData, appInfo);
            Field boundApplication = activityThreadClass.getDeclaredField("mBoundApplication");
            boundApplication.setAccessible(true);
            boundApplication.set(thread, bindData);
        } catch (Throwable ignored) {
        }
    }

    private static Context resolveContext(Object thread) {
        if (thread != null) {
            try {
                Class<?> activityThreadClass = Class.forName("android.app.ActivityThread");
                Method method = activityThreadClass.getDeclaredMethod("getSystemContext");
                method.setAccessible(true);
                Object value = method.invoke(thread);
                if (value instanceof Context) {
                    return (Context) value;
                }
            } catch (Throwable ignored) {
            }
            try {
                Class<?> impl = Class.forName("android.app.ContextImpl");
                Method method = impl.getDeclaredMethod("createSystemContext", Class.forName("android.app.ActivityThread"));
                method.setAccessible(true);
                Object value = method.invoke(null, thread);
                if (value instanceof Context) {
                    return (Context) value;
                }
            } catch (Throwable ignored) {
            }
        }
        try {
            Class<?> activityThreadClass = Class.forName("android.app.ActivityThread");
            Method systemMain = activityThreadClass.getDeclaredMethod("systemMain");
            systemMain.setAccessible(true);
            Object value = systemMain.invoke(null);
            if (value != null) {
                Method getSystemContext = activityThreadClass.getDeclaredMethod("getSystemContext");
                getSystemContext.setAccessible(true);
                Object context = getSystemContext.invoke(value);
                if (context instanceof Context) {
                    return (Context) context;
                }
            }
        } catch (Throwable ignored) {
        }
        return null;
    }

    private static void installApplicationContext(Object thread, Context context) {
        try {
            Class<?> applicationClass = Class.forName("android.app.Application");
            Class<?> instrumentationClass = Class.forName("android.app.Instrumentation");
            Method newApplication = instrumentationClass.getDeclaredMethod("newApplication", Class.class, Context.class);
            newApplication.setAccessible(true);
            Object application = newApplication.invoke(null, applicationClass, context);
            Field field = Class.forName("android.app.ActivityThread").getDeclaredField("mInitialApplication");
            field.setAccessible(true);
            field.set(thread, application);
        } catch (Throwable ignored) {
        }
    }

    private static void loadDeviceProperties() {
        marketName = systemProperty("ro.product.marketname");
        releaseVersion = systemProperty("ro.build.version.release");
    }

    private static String systemProperty(String key) {
        try {
            Class<?> props = Class.forName("android.os.SystemProperties");
            try {
                Method get = props.getDeclaredMethod("get", String.class, String.class);
                get.setAccessible(true);
                Object value = get.invoke(null, key, "");
                return value == null ? "" : value.toString().trim();
            } catch (NoSuchMethodException ignored) {
                Method get = props.getDeclaredMethod("get", String.class);
                get.setAccessible(true);
                Object value = get.invoke(null, key);
                return value == null ? "" : value.toString().trim();
            }
        } catch (Throwable ignored) {
            return "";
        }
    }

    private static void setToken(String token) {
        tokenBytes = token.getBytes(StandardCharsets.UTF_8);
    }

    private static void handle(Socket socket) {
        try (Socket s = socket) {
            s.setSoTimeout(20000);
            InputStream in = new BufferedInputStream(s.getInputStream());
            OutputStream out = new BufferedOutputStream(s.getOutputStream());
            while (true) {
                String requestLine = readLine(in);
                if (requestLine == null || requestLine.isEmpty()) {
                    break;
                }
                String[] parts = requestLine.split(" ");
                if (parts.length < 2) {
                    break;
                }
                Map<String, String> headers = new HashMap<>();
                String line;
                while ((line = readLine(in)) != null && !line.isEmpty()) {
                    int colon = line.indexOf(':');
                    if (colon > 0) {
                        headers.put(line.substring(0, colon).trim().toLowerCase(), line.substring(colon + 1).trim());
                    }
                }
                boolean close = "close".equalsIgnoreCase(headers.get("connection"));
                String got = headers.get("x-pmd-token");
                if (got == null || !MessageDigest.isEqual(tokenBytes, got.getBytes(StandardCharsets.UTF_8))) {
                    writeResponse(out, 403, "text/plain; charset=utf-8", "forbidden".getBytes(StandardCharsets.UTF_8), close);
                    if (close) break;
                    continue;
                }
                int status = 200;
                String contentType = "text/plain; charset=utf-8";
                byte[] body;
                try {
                    URI uri = new URI(parts[1]);
                    String path = uri.getPath();
                    Map<String, String> params = parseQuery(uri.getRawQuery());
                    if ("/ping".equals(path)) {
                        body = "ok".getBytes(StandardCharsets.UTF_8);
                    } else if ("/device".equals(path)) {
                        body = devicePayload().getBytes(StandardCharsets.UTF_8);
                    } else if ("/list".equals(path)) {
                        body = handleList(params).getBytes(StandardCharsets.UTF_8);
                    } else if ("/thumbnail".equals(path)) {
                        body = handleThumbnail(params);
                        contentType = "application/octet-stream";
                    } else if ("/revision".equals(path)) {
                        String revision;
                        synchronized (revisionLock) {
                            long now = System.nanoTime() / 1000000L;
                            if (cachedRevision.isEmpty() || now - lastRevisionAt >= REVISION_TTL_MS) {
                                cachedRevision = computeRevision();
                                lastRevisionAt = now;
                            }
                            revision = cachedRevision;
                        }
                        body = revision.getBytes(StandardCharsets.UTF_8);
                    } else {
                        status = 404;
                        body = "not found".getBytes(StandardCharsets.UTF_8);
                    }
                } catch (Exception exc) {
                    status = 500;
                    body = ("error: " + exc.getClass().getSimpleName() + ": " + exc.getMessage()).getBytes(StandardCharsets.UTF_8);
                }
                writeResponse(out, status, contentType, body, close);
                if (close) break;
            }
        } catch (Exception ignored) {
            // Connection closed by peer.
        }
    }

    private static String devicePayload() {
        return "marketname=" + clean(marketName) + "\nrelease=" + clean(releaseVersion) + "\n";
    }

    private static String handleList(Map<String, String> params) throws IOException {
        int limit = 100;
        try {
            limit = Math.min(MAX_LIST_LIMIT, Math.max(1, Integer.parseInt(params.getOrDefault("limit", "100"))));
        } catch (NumberFormatException ignored) {
        }
        String[] projection = {"_id", "_data", "_display_name", "date_added", "date_modified", "_size", "media_type", "mime_type", "width", "height", "duration"};
        Cursor cursor = resolver.query(
            Uri.parse("content://media/external/file"),
            projection,
            "media_type=1 OR media_type=3",
            null,
            "date_added DESC"
        );
        if (cursor == null) {
            throw new IOException("MediaStore cursor is null");
        }
        StringBuilder builder = new StringBuilder(16384);
        Set<String> directories = new LinkedHashSet<>();
        int count = 0;
        try {
            while (count < limit && cursor.moveToNext()) {
                builder.append("Row: ").append(count);
                for (int i = 0; i < projection.length; i++) {
                    builder.append(i == 0 ? " " : ", ").append(projection[i]).append("=");
                    if (cursor.isNull(i)) {
                        builder.append("NULL");
                    } else if (i == 0 || i == 3 || i == 4 || i == 5 || i == 6 || i == 9 || i == 10) {
                        builder.append(cursor.getLong(i));
                    } else if (i == 8) {
                        builder.append(cursor.getInt(i));
                    } else {
                        builder.append(clean(cursor.getString(i)));
                    }
                }
                builder.append('\n');
                String remotePath = cursor.getString(1);
                if (remotePath != null) {
                    String directory = parentDirectory(remotePath);
                    if (directory != null) {
                        directories.add(directory);
                    }
                }
                count++;
            }
        } finally {
            cursor.close();
        }
        listDirs = Collections.unmodifiableSet(new HashSet<>(directories));
        lastRevisionAt = 0L;
        return builder.toString();
    }

    private static byte[] handleThumbnail(Map<String, String> params) throws IOException {
        String kind = params.getOrDefault("kind", "image");
        String id = params.get("id");
        if (id == null || !id.matches("[0-9]{1,19}")) {
            throw new IOException("invalid media id");
        }
        String bucket = "video".equals(kind) ? "video" : "images";
        String base = "content://media/external/" + bucket + "/media/" + id;
        byte[] bytes = null;
        try {
            bytes = readLimited(resolver.openInputStream(Uri.parse(base + "/thumbnail")), MAX_THUMBNAIL_BYTES);
        } catch (Throwable ignored) {
        }
        if (bytes == null || bytes.length == 0) {
            try {
                Bitmap bitmap = resolver.loadThumbnail(Uri.parse(base), new Size(512, 512), null);
                if (bitmap != null) {
                    ByteArrayOutputStream buffer = new ByteArrayOutputStream(32768);
                    try {
                        if (bitmap.compress(Bitmap.CompressFormat.JPEG, 85, buffer)) {
                            bytes = buffer.toByteArray();
                        }
                    } finally {
                        bitmap.recycle();
                    }
                }
            } catch (Throwable ignored) {
            }
        }
        if (bytes == null || bytes.length == 0) {
            throw new IOException("thumbnail unavailable");
        }
        return bytes;
    }

    private static byte[] readLimited(InputStream in, int maxBytes) throws IOException {
        if (in == null) {
            return null;
        }
        try (InputStream source = in) {
            ByteArrayOutputStream buffer = new ByteArrayOutputStream(32768);
            byte[] chunk = new byte[8192];
            int n;
            while ((n = source.read(chunk)) > 0) {
                buffer.write(chunk, 0, n);
                if (buffer.size() > maxBytes) {
                    throw new IOException("thumbnail too large");
                }
            }
            byte[] bytes = buffer.toByteArray();
            return bytes.length == 0 ? null : bytes;
        }
    }

    private static String computeRevision() {
        TreeSet<String> directories = new TreeSet<>();
        for (String standard : STANDARD_DIRS) {
            directories.add(standard);
        }
        for (String root : ALBUM_ROOTS) {
            File[] children = new File(root).listFiles();
            if (children == null) {
                continue;
            }
            for (File child : children) {
                if (child.isDirectory()) {
                    String path = normalize(child.getPath());
                    if (path != null) {
                        directories.add(path);
                    }
                }
            }
        }
        directories.addAll(listDirs);
        StringBuilder builder = new StringBuilder(8192);
        int lines = 0;
        for (String directory : directories) {
            if (lines >= MAX_REVISION_LINES) {
                break;
            }
            if (directory == null || !directory.startsWith("/") || directory.indexOf('\n') >= 0 || directory.indexOf('\r') >= 0) {
                continue;
            }
            File file = new File(directory);
            if (!file.exists()) {
                continue;
            }
            builder.append(file.lastModified() / 1000L).append(' ').append(file.length()).append(' ').append(directory).append('\n');
            lines++;
        }
        if (lines == 0) {
            return "";
        }
        return sha256Hex(builder.toString());
    }

    private static String parentDirectory(String remotePath) {
        String normalized = normalize(remotePath);
        if (normalized == null) {
            return null;
        }
        int slash = normalized.lastIndexOf('/');
        if (slash <= 0) {
            return "/";
        }
        return normalized.substring(0, slash);
    }

    private static String normalize(String path) {
        if (path == null) {
            return null;
        }
        String p = path;
        if (p.equals("/storage/emulated/0")) {
            p = "/sdcard";
        } else if (p.startsWith("/storage/emulated/0/")) {
            p = "/sdcard/" + p.substring("/storage/emulated/0/".length());
        }
        while (p.length() > 1 && p.endsWith("/")) {
            p = p.substring(0, p.length() - 1);
        }
        return p;
    }

    private static String sha256Hex(String text) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] hash = digest.digest(text.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(hash.length * 2);
            for (byte value : hash) {
                hex.append(Character.forDigit((value >> 4) & 0xf, 16));
                hex.append(Character.forDigit(value & 0xf, 16));
            }
            return hex.toString();
        } catch (Exception exc) {
            return "";
        }
    }

    private static String clean(String value) {
        if (value == null) {
            return "NULL";
        }
        return value.replace('\n', ' ').replace('\r', ' ');
    }

    private static Map<String, String> parseQuery(String rawQuery) {
        Map<String, String> params = new HashMap<>();
        if (rawQuery == null || rawQuery.isEmpty()) {
            return params;
        }
        for (String pair : rawQuery.split("&")) {
            int eq = pair.indexOf('=');
            try {
                String key = eq >= 0 ? URLDecoder.decode(pair.substring(0, eq), "UTF-8") : URLDecoder.decode(pair, "UTF-8");
                String value = eq >= 0 ? URLDecoder.decode(pair.substring(eq + 1), "UTF-8") : "";
                params.put(key, value);
            } catch (Exception ignored) {
            }
        }
        return params;
    }

    private static void writeResponse(OutputStream out, int status, String contentType, byte[] body, boolean close) throws IOException {
        String reason = status == 200 ? "OK" : status == 403 ? "Forbidden" : status == 404 ? "Not Found" : "Internal Server Error";
        StringBuilder head = new StringBuilder();
        head.append("HTTP/1.1 ").append(status).append(' ').append(reason).append("\r\n");
        head.append("Content-Type: ").append(contentType).append("\r\n");
        head.append("Content-Length: ").append(body.length).append("\r\n");
        head.append("Connection: ").append(close ? "close" : "keep-alive").append("\r\n\r\n");
        out.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
        out.write(body);
        out.flush();
    }

    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream buffer = new ByteArrayOutputStream(128);
        int b;
        while ((b = in.read()) >= 0) {
            if (b == '\n') {
                break;
            }
            if (b != '\r') {
                buffer.write(b);
            }
            if (buffer.size() > 16384) {
                throw new IOException("header line too long");
            }
        }
        if (b < 0 && buffer.size() == 0) {
            return null;
        }
        return buffer.toString("UTF-8");
    }
}