package android.database;
public interface Cursor extends java.io.Closeable {
    boolean moveToNext();
    boolean isNull(int columnIndex);
    String getString(int columnIndex);
    long getLong(int columnIndex);
    int getInt(int columnIndex);
    void close();
}
