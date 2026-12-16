package android.content;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.net.Uri;
public class ContentResolver {
    public ContentResolver(Context context) {}
    protected IContentProvider acquireProvider(Context c, String name) { throw new RuntimeException("stub"); }
    protected IContentProvider acquireUnstableProvider(Context c, String name) { throw new RuntimeException("stub"); }
    public boolean releaseProvider(IContentProvider p) { throw new RuntimeException("stub"); }
    public boolean releaseUnstableProvider(IContentProvider p) { throw new RuntimeException("stub"); }
    public void unstableProviderDied(IContentProvider p) { throw new RuntimeException("stub"); }
    public final Cursor query(Uri uri, String[] projection, String selection, String[] selectionArgs, String sortOrder) { throw new RuntimeException("stub"); }
    public final java.io.InputStream openInputStream(Uri uri) throws java.io.FileNotFoundException { throw new RuntimeException("stub"); }
    public final Bitmap loadThumbnail(Uri uri, android.util.Size size, android.os.CancellationSignal signal) throws java.io.IOException { throw new RuntimeException("stub"); }
}
