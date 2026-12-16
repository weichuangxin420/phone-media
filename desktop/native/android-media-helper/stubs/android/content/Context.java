package android.content;
public abstract class Context {
    public abstract ContentResolver getContentResolver();
    public abstract String getPackageName();
    public abstract String getOpPackageName();
    public AttributionSource getAttributionSource() { return null; }
    public Context getApplicationContext() { return this; }
    public Context createPackageContext(String packageName, int flags) { return this; }
    public int getDeviceId() { return 0; }
}
