package android.content;
public class ContextWrapper extends Context {
    protected Context mBase;
    public ContextWrapper(Context base) { mBase = base; }
    @Override public ContentResolver getContentResolver() { return mBase.getContentResolver(); }
    @Override public String getPackageName() { return mBase.getPackageName(); }
    @Override public String getOpPackageName() { return mBase.getOpPackageName(); }
    @Override public AttributionSource getAttributionSource() { return mBase.getAttributionSource(); }
    @Override public Context getApplicationContext() { return mBase.getApplicationContext(); }
    @Override public Context createPackageContext(String packageName, int flags) { return mBase.createPackageContext(packageName, flags); }
}
