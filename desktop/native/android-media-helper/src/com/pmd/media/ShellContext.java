package com.pmd.media;

import android.content.AttributionSource;
import android.content.ContentResolver;
import android.content.Context;
import android.content.ContextWrapper;
import android.content.IContentProvider;
import android.os.Binder;
import android.os.IBinder;
import android.os.Process;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.concurrent.ConcurrentHashMap;

/** Shell-UID context mirroring scrcpy's FakeContext so MediaStore accepts our queries. */
final class ShellContext extends ContextWrapper {
    static final String PACKAGE_NAME = "com.android.shell";
    private final ContentResolver resolver;
    private final IBinder token = new Binder();
    private final ConcurrentHashMap<String, IContentProvider> providers = new ConcurrentHashMap<>();
    private volatile Object activityManager;

    ShellContext(Context base) {
        super(base);
        resolver = new ContentResolver(this) {
            @Override
            protected IContentProvider acquireProvider(Context c, String name) {
                return acquireExternal(name);
            }

            @Override
            protected IContentProvider acquireUnstableProvider(Context c, String name) {
                return acquireExternal(name);
            }

            @Override
            public boolean releaseProvider(IContentProvider provider) {
                return true;
            }

            @Override
            public boolean releaseUnstableProvider(IContentProvider provider) {
                return true;
            }

            @Override
            public void unstableProviderDied(IContentProvider provider) {
                providers.clear();
            }
        };
    }

    @Override
    public String getPackageName() {
        return PACKAGE_NAME;
    }

    @Override
    public String getOpPackageName() {
        return PACKAGE_NAME;
    }

    @Override
    public AttributionSource getAttributionSource() {
        AttributionSource.Builder builder = new AttributionSource.Builder(Process.SHELL_UID);
        builder.setPackageName(PACKAGE_NAME);
        return builder.build();
    }

    @Override
    public Context getApplicationContext() {
        return this;
    }

    @Override
    public Context createPackageContext(String packageName, int flags) {
        return this;
    }

    // Android 14+ 可能由系统框架调用；与 scrcpy FakeContext 保持一致。
    @Override
    public int getDeviceId() {
        return 0;
    }

    @Override
    public ContentResolver getContentResolver() {
        return resolver;
    }

    private Object resolveActivityManager() {
        Object cached = activityManager;
        if (cached != null) {
            return cached;
        }
        // 与 scrcpy ActivityManager 包装保持一致：优先 ActivityManagerNative.getDefault()，
        // 失败再退回 ActivityManager.getService()。
        try {
            Class<?> nativeClass = Class.forName("android.app.ActivityManagerNative");
            Method getDefault = nativeClass.getDeclaredMethod("getDefault");
            getDefault.setAccessible(true);
            cached = getDefault.invoke(null);
        } catch (Throwable ignored) {
        }
        if (cached == null) {
            try {
                Class<?> amClass = Class.forName("android.app.ActivityManager");
                Method getService = amClass.getDeclaredMethod("getService");
                getService.setAccessible(true);
                cached = getService.invoke(null);
            } catch (Throwable ignored) {
            }
        }
        if (cached != null) {
            activityManager = cached;
        }
        return cached;
    }

    private IContentProvider acquireExternal(String name) {
        IContentProvider existing = providers.get(name);
        if (existing != null) {
            return existing;
        }
        try {
            Object manager = resolveActivityManager();
            if (manager == null) {
                return null;
            }
            Method method = null;
            Object[] args = null;
            try {
                method = manager.getClass().getMethod("getContentProviderExternal", String.class, int.class, IBinder.class, String.class);
                args = new Object[]{name, 0, token, null};
            } catch (NoSuchMethodException ignored) {
                method = manager.getClass().getMethod("getContentProviderExternal", String.class, int.class, IBinder.class);
                args = new Object[]{name, 0, token};
            }
            method.setAccessible(true);
            Object holder = method.invoke(manager, args);
            if (holder == null) {
                return null;
            }
            Field providerField = holder.getClass().getDeclaredField("provider");
            providerField.setAccessible(true);
            Object provider = providerField.get(holder);
            if (provider instanceof IContentProvider) {
                IContentProvider typed = (IContentProvider) provider;
                providers.put(name, typed);
                return typed;
            }
        } catch (Throwable ignored) {
            // Fall back to null: callers handle missing provider with their own error path.
        }
        return null;
    }
}