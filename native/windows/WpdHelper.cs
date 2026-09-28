// WpdHelper.cs - Windows Portable Devices (WPD/PTP) helper for iphone-media-desktop.
//
// WHY THIS IS A SEPARATE PROCESS rather than a Python COM client:
//   On the target machine IPortableDevice::Open is refused with E_ACCESSDENIED
//   for every non-SYSTEM token that carries access bits (see OpenDevice below).
//   The media path therefore has to run in a SYSTEM context, and the only
//   portable way to do that from the app is to launch a helper process under a
//   different identity. A pure-Python comtypes client could not be launched
//   that way without also dragging a Python interpreter into that context, and
//   the project already shells out to a native binary for every other device
//   protocol (adb, hdc), so this matches the existing shape.
//
// OUTPUT CONTRACT: exactly one JSON object per invocation, written to stdout,
// terminated by a newline. Everything else (progress, diagnostics) goes to
// stderr so a caller can parse stdout unconditionally. Non-ASCII is emitted as
// UTF-8 and must be read as UTF-8 - see SetOutputEncoding in Main.
//
// EXIT CODES: 0 ok, 2 no device, 3 no media, 4 access denied, 5 object not
// found, 6 read failed, 64 usage, 70 internal error.
//
// Build: scripts/build_windows_wpd_helper.ps1 (uses the .NET Framework csc.exe
// that ships with Windows; no Visual Studio or Windows SDK required).

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Interop.PortableDeviceApiLib;
// The generated interop assembly also declares IStream (imported from oaidl).
// Alias the BCL one so the two are not ambiguous; both carry
// IID 0000000C-0000-0000-C000-000000000046.
using ComIStream = System.Runtime.InteropServices.ComTypes.IStream;

namespace PhoneMediaWpd
{
    // ---------------------------------------------------------------------
    // Both interfaces below are hand-declared because the type-library
    // importer cannot marshal their string-array parameters: it turns
    // "LPWSTR* + size_is(*pc)" into a single "out String", which corrupts the
    // call. Vtable order and IIDs were read back from the interop assembly
    // this machine generated from its own PortableDeviceApi typelib, not
    // guessed.
    // ---------------------------------------------------------------------

    [ComImport, Guid("A1567595-4C2F-4574-A6FA-ECEF917B9A40"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IPortableDeviceManagerX
    {
        // GetDevices is a two-call API: first with a null array and count=0 to
        // learn how many devices exist, then again with a pre-sized array.
        // Declaring this as "out string[]" makes the marshaller allocate from
        // the *input* count (0), so the device fills a zero-length buffer and
        // the call silently reports no devices at all. It must be [In, Out]
        // with an in/out count instead.
        void GetDevices(
            [In, Out, MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr, SizeParamIndex = 1)] string[] ids,
            ref uint count);
        void RefreshDeviceList();
        void GetDeviceFriendlyName([MarshalAs(UnmanagedType.LPWStr)] string id,
            [MarshalAs(UnmanagedType.LPWStr)] StringBuilder name, ref uint cch);
        void GetDeviceDescription([MarshalAs(UnmanagedType.LPWStr)] string id,
            [MarshalAs(UnmanagedType.LPWStr)] StringBuilder desc, ref uint cch);
        void GetDeviceManufacturer([MarshalAs(UnmanagedType.LPWStr)] string id,
            [MarshalAs(UnmanagedType.LPWStr)] StringBuilder man, ref uint cch);
        void GetDeviceProperty([MarshalAs(UnmanagedType.LPWStr)] string id,
            [MarshalAs(UnmanagedType.LPWStr)] string prop, IntPtr data, ref uint cb, out uint type);
        void GetPrivateDevices(
            [In, Out, MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr, SizeParamIndex = 1)] string[] ids,
            ref uint count);
    }

    [ComImport, Guid("10ECE955-CF41-4728-BFA0-41EEDF1BBF19"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IEnumPortableDeviceObjectIDsX
    {
        // Same shape as IPortableDeviceManagerX.GetDevices, and for the same
        // reason: the typelib importer collapses "LPWSTR* + size_is(cObjects)"
        // into a single out String, which is not what the callee does. It
        // writes up to cObjects LPWSTRs into a CALLER-allocated array, so the
        // array must be pre-sized and [In, Out], with the count as in/out.
        //
        // Measured, not assumed: declared as "out IntPtr" the callee wrote the
        // first LPWSTR straight into the 8-byte slot, so the slot held the
        // address of the string "s100" and dereferencing it as an array of
        // pointers faulted inside mscorlib (0xC0000005 at PtrToStringUni).
        void Next(uint cObjects,
            [In, Out, MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr, SizeParamIndex = 0)] string[] objIds,
            ref uint fetched);
        void Skip(uint cObjects);
        void Reset();
    }

    internal sealed class HelperException : Exception
    {
        public readonly int ExitCode;
        public readonly string Code;

        public HelperException(string code, int exitCode, string message) : base(message)
        {
            this.Code = code;
            this.ExitCode = exitCode;
        }
    }

    /// <summary>Minimal JSON writer. Emitting by hand avoids taking a
    /// reference on System.Web.Extensions or System.Runtime.Serialization,
    /// both of which would have to be present in the shipped package.</summary>
    internal sealed class Json
    {
        private readonly StringBuilder sb = new StringBuilder();
        private bool first = true;

        public Json Obj()
        {
            Comma();
            sb.Append('{');
            first = true;
            return this;
        }

        public Json Field(string name, string value)
        {
            Comma();
            WriteString(name);
            sb.Append(':');
            if (value == null) sb.Append("null"); else WriteString(value);
            first = false;
            return this;
        }

        public Json Field(string name, long value)
        {
            Comma();
            WriteString(name);
            sb.Append(':').Append(value.ToString(CultureInfo.InvariantCulture));
            first = false;
            return this;
        }

        public Json Field(string name, bool value)
        {
            Comma();
            WriteString(name);
            sb.Append(':').Append(value ? "true" : "false");
            first = false;
            return this;
        }

        public Json FieldNull(string name)
        {
            Comma();
            WriteString(name);
            sb.Append(":null");
            first = false;
            return this;
        }

        /// <summary>Begins an array field. Caller emits items with Raw/Item.</summary>
        public Json ArrayField(string name)
        {
            Comma();
            WriteString(name);
            sb.Append(":[");
            first = true;
            return this;
        }

        public Json Item(Json item)
        {
            Comma();
            sb.Append(item.ToString());
            first = false;
            return this;
        }

        public Json EndArray()
        {
            sb.Append(']');
            first = false;
            return this;
        }

        public Json End()
        {
            sb.Append('}');
            first = false;
            return this;
        }

        private void Comma()
        {
            if (!first) sb.Append(',');
            first = false;
        }

        private void WriteString(string s)
        {
            sb.Append('"');
            foreach (char c in s)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\b': sb.Append("\\b"); break;
                    case '\f': sb.Append("\\f"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < ' ') sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
            sb.Append('"');
        }

        public override string ToString()
        {
            return sb.ToString();
        }
    }

    internal sealed class ObjInfo
    {
        public string Id = "";
        public string PersistentId = null;
        public string Name = "";
        public string OriginalName = "";
        public ulong Size;
        public bool HasSize;
        public Guid ContentType = Guid.Empty;
        public bool HasContentType;
        public Guid Format = Guid.Empty;
        public bool HasFormat;
        public string DateCreated;
        public string DateModified;
        public bool Folder;
        public int ResourceCount = -1;

        /// <summary>The name a user should see. iOS reports the real filename
        /// in WPD_OBJECT_ORIGINAL_FILE_NAME and leaves WPD_OBJECT_NAME as a
        /// display string, so prefer the former when present.</summary>
        public string DisplayName
        {
            get { return OriginalName.Length > 0 ? OriginalName : Name; }
        }
    }

    internal sealed class ObjectCollection
    {
        public List<ObjInfo> Items = new List<ObjInfo>();
        public bool Partial;
    }

    internal sealed class DeviceInfo
    {
        public string Id = "";
        public string FriendlyName = "";
        public string Description = "";
        public string Manufacturer = "";
    }

    /// <summary>An open device plus the interfaces derived from it. Holding
    /// this means holding an IPortableDevice; call Dispose to release it.</summary>
    internal sealed class DeviceSession : IDisposable
    {
        public IPortableDevice Device;
        public IPortableDeviceContent Content;
        public IPortableDeviceProperties Props;
        public IPortableDeviceResources Resources;
        public DeviceInfo Info;
        /// <summary>The property keys every object is described with, built
        /// once. Rebuilding it per object allocates a COM collection per item,
        /// which across a camera roll is thousands of objects.</summary>
        public IPortableDeviceKeyCollection MetaKeySet;
        /// <summary>Object id of the media root, or null when none was found.</summary>
        public string MediaRootId;
        /// <summary>True when the media root is a DCIM folder under a storage
        /// root; false when the storage root itself holds the albums (the
        /// layout iOS 26 actually uses).</summary>
        public bool MediaRootIsDcim;
        public List<ObjInfo> Albums = new List<ObjInfo>();

        public void Dispose()
        {
            if (MetaKeySet != null) { try { Marshal.FinalReleaseComObject(MetaKeySet); } catch { } MetaKeySet = null; }
            if (Resources != null) { try { Marshal.FinalReleaseComObject(Resources); } catch { } Resources = null; }
            if (Props != null) { try { Marshal.FinalReleaseComObject(Props); } catch { } Props = null; }
            if (Content != null) { try { Marshal.FinalReleaseComObject(Content); } catch { } Content = null; }
            if (Device != null) { try { Device.Close(); } catch { } try { Marshal.FinalReleaseComObject(Device); } catch { } Device = null; }
        }
    }

    public static class Program
    {
        const string DEVICE_OBJECT_ID = "DEVICE";
        const uint FLAGS_NONE = 0;
        // Deliberately int, not uint: the imported signature of
        // IPortableDeviceResources::GetStream declares this parameter as the
        // STGM access enum, and a constant 0 converts to either an int or a
        // uint parameter, while a const uint would only compile against one.
        const int STREAM_READ = 0;
        const int BUFFER_BYTES = 256 * 1024;

        static readonly Guid FMTID_OBJECT = new Guid("EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C");
        static readonly Guid FMTID_CLIENT = new Guid("204D9F0C-2292-4080-9F42-40664E70F859");

        static readonly Guid CLSID_MANAGER = new Guid("0AF10CEC-2ECD-4B92-9581-34F6AE0637F3");
        static readonly Guid CLSID_DEVICE = new Guid("728A21C5-3D9E-48D7-9810-864848F0F404");
        static readonly Guid CLSID_VALUES = new Guid("0C15D503-D017-47CE-9016-7B3F978721CC");
        static readonly Guid CLSID_KEYCOLL = new Guid("DE2D022D-2480-43BE-97F0-D1FA2CF98F4F");

        const uint PID_OBJECT_ID = 2;
        const uint PID_OBJECT_NAME = 4;
        const uint PID_OBJECT_PERSISTENT_UNIQUE_ID = 5;
        const uint PID_OBJECT_FORMAT = 6;
        const uint PID_OBJECT_CONTENT_TYPE = 7;
        const uint PID_OBJECT_SIZE = 11;
        const uint PID_OBJECT_ORIGINAL_FILE_NAME = 12;
        const uint PID_OBJECT_DATE_CREATED = 18;
        const uint PID_OBJECT_DATE_MODIFIED = 19;

        const uint PID_CLIENT_NAME = 2;
        const uint PID_CLIENT_MAJOR_VERSION = 3;
        const uint PID_CLIENT_MINOR_VERSION = 4;
        const uint PID_CLIENT_REVISION = 5;
        const uint PID_CLIENT_SECURITY_QUALITY_OF_SERVICE = 8;
        // PID 9 of FMTID_CLIENT, read from the SDK header rather than guessed:
        //   DEFINE_PROPERTYKEY( WPD_CLIENT_DESIRED_ACCESS, 0x204D9F0C, 0x2292,
        //     0x4080, 0x9F, 0x42, 0x40, 0x66, 0x4E, 0x70, 0xF8, 0x59 , 9 );
        const uint PID_CLIENT_DESIRED_ACCESS = 9;
        const uint PID_CLIENT_SHARE_MODE = 10;

        const string BUILD = "wpd-helper-1";

        static int Main(string[] args)
        {
            // Filenames and album names are not ASCII. Without this the
            // redirected stdout is written in the console's OEM code page and
            // the caller reads mojibake.
            try { Console.OutputEncoding = new UTF8Encoding(false); }
            catch { }

            string mode = args.Length > 0 ? args[0] : "";
            try
            {
                switch (mode)
                {
                    case "devices": return CmdDevices();
                    case "list": return CmdList(args);
                    case "read": return CmdRead(args);
                    case "thumbnail": return CmdThumbnail(args);
                    case "resources": return CmdResources(args);
                    case "version": return CmdVersion();
                    default:
                        Usage();
                        return 64;
                }
            }
            catch (HelperException ex)
            {
                EmitError(ex.Code, ex.Message);
                return ex.ExitCode;
            }
            catch (Exception ex)
            {
                EmitError("internal_error", Describe(ex));
                return 70;
            }
        }

        /// <summary>Prints the usage text and still emits a JSON object, so the
        /// caller can parse stdout unconditionally no matter which path was
        /// taken - including a bad-usage path.</summary>
        static void Usage()
        {
            Console.Error.WriteLine(
                "usage: wpd-helper.exe devices\n" +
                "       wpd-helper.exe list [--device-index N] [--limit N]\n" +
                "                           [--thumb-dir DIR --thumb-count N]\n" +
                "       wpd-helper.exe read --out PATH [--device-index N] --object ID [--persistent PID]\n" +
                "       wpd-helper.exe thumbnail --out PATH [--device-index N] --object ID [--persistent PID]\n" +
                "       wpd-helper.exe resources [--device-index N] --object ID [--persistent PID]\n" +
                "       wpd-helper.exe version");
            EmitError("usage", "unrecognised or missing command");
        }

        static void EmitError(string code, string message)
        {
            Json j = new Json();
            j.Obj().Field("ok", false).Field("code", code).Field("error", message).End();
            Console.Out.WriteLine(j.ToString());
            Console.Out.Flush();
        }

        static string Describe(Exception ex)
        {
            uint hr = 0;
            try { hr = (uint)Marshal.GetHRForException(ex); } catch { }
            return ex.GetType().Name + " 0x" + hr.ToString("X8") + ": " + ex.Message;
        }

        static bool IsAccessDenied(Exception ex)
        {
            try { return (uint)Marshal.GetHRForException(ex) == 0x80070005u; }
            catch { return false; }
        }

        /// <summary>Wraps a device operation so an E_ACCESSDENIED surfaces as a
        /// distinct exit code. The Python side uses that code to decide whether
        /// to fall back to a SYSTEM-context launch, so it must not be folded
        /// into the generic error path.</summary>
        static T Guarded<T>(Func<T> body)
        {
            try
            {
                return body();
            }
            catch (Exception ex)
            {
                if (IsAccessDenied(ex)) throw new HelperException("access_denied", 4, Describe(ex));
                throw;
            }
        }

        // ============================ argument parsing ========================

        static string ArgValue(string[] args, string name)
        {
            for (int i = 1; i < args.Length - 1; i++)
            {
                if (args[i] == name) return args[i + 1];
            }
            return null;
        }

        static int ArgInt(string[] args, string name, int fallback)
        {
            string raw = ArgValue(args, name);
            if (raw == null) return fallback;
            int value;
            if (!int.TryParse(raw, NumberStyles.Integer, CultureInfo.InvariantCulture, out value))
                throw new HelperException("usage", 64, "invalid value for " + name + ": " + raw);
            return value;
        }

        static string RequireArg(string[] args, string name)
        {
            string raw = ArgValue(args, name);
            if (string.IsNullOrEmpty(raw))
                throw new HelperException("usage", 64, "missing required argument " + name);
            return raw;
        }

        // ============================ device list ============================

        static IPortableDeviceManagerX GetManager()
        {
            return (IPortableDeviceManagerX)NewCom(CLSID_MANAGER);
        }

        static object NewCom(Guid clsid)
        {
            return Activator.CreateInstance(Type.GetTypeFromCLSID(clsid));
        }

        static string[] DeviceIds(IPortableDeviceManagerX mgr)
        {
            uint count = 0;
            mgr.GetDevices(null, ref count);
            if (count == 0) return new string[0];
            string[] ids = new string[count];
            mgr.GetDevices(ids, ref count);
            List<string> keep = new List<string>();
            for (int i = 0; i < ids.Length && i < count; i++)
            {
                if (ids[i] != null) keep.Add(ids[i]);
            }
            return keep.ToArray();
        }

        static string NameOf(IPortableDeviceManagerX mgr, string id, int which)
        {
            try
            {
                StringBuilder sb = new StringBuilder(512);
                uint cch = (uint)sb.Capacity;
                if (which == 0) mgr.GetDeviceFriendlyName(id, sb, ref cch);
                else if (which == 1) mgr.GetDeviceDescription(id, sb, ref cch);
                else mgr.GetDeviceManufacturer(id, sb, ref cch);
                return sb.ToString();
            }
            catch
            {
                return "";
            }
        }

        static List<DeviceInfo> EnumerateDevices()
        {
            IPortableDeviceManagerX mgr = GetManager();
            mgr.RefreshDeviceList();
            string[] ids = DeviceIds(mgr);
            List<DeviceInfo> result = new List<DeviceInfo>();
            for (int i = 0; i < ids.Length; i++)
            {
                DeviceInfo d = new DeviceInfo();
                d.Id = ids[i];
                d.FriendlyName = NameOf(mgr, ids[i], 0);
                d.Description = NameOf(mgr, ids[i], 1);
                d.Manufacturer = NameOf(mgr, ids[i], 2);
                result.Add(d);
            }
            return result;
        }

        static int CmdDevices()
        {
            List<DeviceInfo> devices = EnumerateDevices();
            Json j = new Json();
            j.Obj().Field("ok", true).Field("build", BUILD);
            j.ArrayField("devices");
            foreach (DeviceInfo d in devices)
            {
                Json item = new Json();
                item.Obj()
                    .Field("id", d.Id)
                    .Field("name", d.FriendlyName)
                    .Field("description", d.Description)
                    .Field("manufacturer", d.Manufacturer)
                    .End();
                j.Item(item);
            }
            j.EndArray().End();
            Console.Out.WriteLine(j.ToString());
            Console.Out.Flush();
            return 0;
        }

        static int CmdVersion()
        {
            Json j = new Json();
            j.Obj().Field("ok", true).Field("build", BUILD)
                .Field("framework", Environment.Version.ToString()).End();
            Console.Out.WriteLine(j.ToString());
            return 0;
        }

        // ============================ open ===================================

        static DeviceSession OpenSession(int deviceIndex)
        {
            List<DeviceInfo> devices = EnumerateDevices();
            if (deviceIndex < 0 || deviceIndex >= devices.Count)
                throw new HelperException("no_device", 2, "no WPD device at index " + deviceIndex
                    + " (found " + devices.Count + ")");

            DeviceSession session = new DeviceSession();
            session.Info = devices[deviceIndex];
            session.Device = (IPortableDevice)NewCom(CLSID_DEVICE);

            IPortableDeviceValues client = (IPortableDeviceValues)NewCom(CLSID_VALUES);
            SetStr(client, FMTID_CLIENT, PID_CLIENT_NAME, "iphone-media-desktop");
            SetU32(client, FMTID_CLIENT, PID_CLIENT_MAJOR_VERSION, 1);
            SetU32(client, FMTID_CLIENT, PID_CLIENT_MINOR_VERSION, 0);
            SetU32(client, FMTID_CLIENT, PID_CLIENT_REVISION, 0);
            // IMPERSONATION. The helper is launched under whatever identity the
            // caller chose, and must act as that identity rather than as the
            // COM server's.
            SetU32(client, FMTID_CLIENT, PID_CLIENT_SECURITY_QUALITY_OF_SERVICE, 2);
            SetU32(client, FMTID_CLIENT, PID_CLIENT_SHARE_MODE, 0);
            // Read+write, and it must NOT be "optimised" down to GENERIC_READ or
            // 0. Measured on the target machine against a real iPhone, same
            // pnpId, same binary:
            //
            //   non-SYSTEM token:   R      -> E_ACCESSDENIED at Open
            //                       R|W    -> E_ACCESSDENIED at Open
            //                       unset  -> E_ACCESSDENIED at Open
            //                       0      -> Open OK, then E_ACCESSDENIED at
            //                                 the first EnumObjects
            //   SYSTEM:             R|W    -> full enumeration and byte reads
            //                       R      -> Open OK
            //                       0      -> Open OK, then EnumObjects denied
            //
            // Two traps here. First, 0 is a hollow success: it opens a handle
            // with no access rights, so the very next call fails - and it fails
            // for SYSTEM too, which makes it look like the device broke rather
            // than like the client asked for nothing. Second, the DACL is not
            // the reason a plain user is refused: raw CreateFileW with
            // GENERIC_READ on the same interface path succeeds for the same
            // token. Whatever refuses Open sits above the filesystem DACL.
            SetU32(client, FMTID_CLIENT, PID_CLIENT_DESIRED_ACCESS, 0xC0000000);

            try
            {
                session.Device.Open(session.Info.Id, client);
            }
            catch
            {
                session.Dispose();
                throw;
            }
            session.Device.Content(out session.Content);
            session.Content.Properties(out session.Props);
            session.Content.Transfer(out session.Resources);

            session.MetaKeySet = (IPortableDeviceKeyCollection)NewCom(CLSID_KEYCOLL);
            for (int i = 0; i < MetaKeys.Length; i++)
            {
                _tagpropertykey k = MetaKeys[i];
                session.MetaKeySet.Add(ref k);
            }
            return session;
        }

        static void SetStr(IPortableDeviceValues v, Guid f, uint p, string s)
        {
            _tagpropertykey k = Key(f, p);
            v.SetStringValue(ref k, s);
        }

        static void SetU32(IPortableDeviceValues v, Guid f, uint p, uint x)
        {
            _tagpropertykey k = Key(f, p);
            v.SetUnsignedIntegerValue(ref k, x);
        }

        static _tagpropertykey Key(Guid fmtid, uint pid)
        {
            _tagpropertykey k = new _tagpropertykey();
            k.fmtid = fmtid;
            k.pid = pid;
            return k;
        }

        // ============================ enumeration ============================

        static List<string> EnumChildren(IPortableDeviceContent content, string parentId)
        {
            const uint BATCH = 64;
            List<string> result = new List<string>();
            IEnumPortableDeviceObjectIDs penum = null;
            try
            {
                content.EnumObjects(FLAGS_NONE, parentId, null, out penum);
                if (penum == null) return result;
                IEnumPortableDeviceObjectIDsX e = (IEnumPortableDeviceObjectIDsX)(object)penum;
                while (true)
                {
                    string[] batch = new string[BATCH];
                    uint fetched = BATCH;   // in/out: the callee overwrites it
                    e.Next(BATCH, batch, ref fetched);
                    if (fetched == 0) break;
                    if (fetched > BATCH) fetched = BATCH;
                    for (int i = 0; i < fetched && i < batch.Length; i++)
                    {
                        if (batch[i] != null) result.Add(batch[i]);
                    }
                    if (fetched < BATCH) break;
                }
            }
            finally
            {
                // One enumerator is created per directory visited. The Apple MTP
                // driver wedges when they are left alive, so release explicitly.
                if (penum != null) { try { Marshal.FinalReleaseComObject(penum); } catch { } }
            }
            return result;
        }

        static bool HasChildren(IPortableDeviceContent content, string objId)
        {
            IEnumPortableDeviceObjectIDs penum = null;
            try
            {
                content.EnumObjects(FLAGS_NONE, objId, null, out penum);
                if (penum == null) return false;
                IEnumPortableDeviceObjectIDsX e = (IEnumPortableDeviceObjectIDsX)(object)penum;
                string[] batch = new string[1];
                uint fetched = 1;
                e.Next(1, batch, ref fetched);
                return fetched > 0;
            }
            catch
            {
                return false;
            }
            finally
            {
                if (penum != null) { try { Marshal.FinalReleaseComObject(penum); } catch { } }
            }
        }

        static readonly _tagpropertykey[] MetaKeys = new _tagpropertykey[] {
            Key(FMTID_OBJECT, PID_OBJECT_ID),
            Key(FMTID_OBJECT, PID_OBJECT_NAME),
            Key(FMTID_OBJECT, PID_OBJECT_PERSISTENT_UNIQUE_ID),
            Key(FMTID_OBJECT, PID_OBJECT_ORIGINAL_FILE_NAME),
            Key(FMTID_OBJECT, PID_OBJECT_SIZE),
            Key(FMTID_OBJECT, PID_OBJECT_CONTENT_TYPE),
            Key(FMTID_OBJECT, PID_OBJECT_FORMAT),
            Key(FMTID_OBJECT, PID_OBJECT_DATE_CREATED),
            Key(FMTID_OBJECT, PID_OBJECT_DATE_MODIFIED),
        };

        static ObjInfo Describe(DeviceSession s, string objId)
        {
            IPortableDeviceValues v = null;
            try
            {
                s.Props.GetValues(objId, s.MetaKeySet, out v);
                ObjInfo o = new ObjInfo();
                o.Id = objId;
                string text;
                ulong u;
                Guid g;
                if (TryStr(v, FMTID_OBJECT, PID_OBJECT_NAME, out text)) o.Name = text;
                if (TryStr(v, FMTID_OBJECT, PID_OBJECT_PERSISTENT_UNIQUE_ID, out text)) o.PersistentId = text;
                if (TryStr(v, FMTID_OBJECT, PID_OBJECT_ORIGINAL_FILE_NAME, out text)) o.OriginalName = text;
                if (TryU64(v, FMTID_OBJECT, PID_OBJECT_SIZE, out u)) { o.Size = u; o.HasSize = true; }
                if (TryGuid(v, FMTID_OBJECT, PID_OBJECT_CONTENT_TYPE, out g)) { o.ContentType = g; o.HasContentType = true; }
                if (TryGuid(v, FMTID_OBJECT, PID_OBJECT_FORMAT, out g)) { o.Format = g; o.HasFormat = true; }
                if (TryStr(v, FMTID_OBJECT, PID_OBJECT_DATE_CREATED, out text)) o.DateCreated = text;
                if (TryStr(v, FMTID_OBJECT, PID_OBJECT_DATE_MODIFIED, out text)) o.DateModified = text;
                return o;
            }
            finally
            {
                // One IPortableDeviceValues per object. Across a camera roll
                // this leaks thousands of COM objects if it is not released.
                // The key collection is NOT released here: it belongs to the
                // session and is reused for every object.
                if (v != null) { try { Marshal.FinalReleaseComObject(v); } catch { } }
            }
        }

        static bool TryStr(IPortableDeviceValues v, Guid f, uint p, out string s)
        {
            _tagpropertykey k = Key(f, p);
            try { v.GetStringValue(ref k, out s); return true; }
            catch { s = null; return false; }
        }

        static bool TryU64(IPortableDeviceValues v, Guid f, uint p, out ulong x)
        {
            _tagpropertykey k = Key(f, p);
            try { v.GetUnsignedLargeIntegerValue(ref k, out x); return true; }
            catch { x = 0; return false; }
        }

        static bool TryGuid(IPortableDeviceValues v, Guid f, uint p, out Guid g)
        {
            _tagpropertykey k = Key(f, p);
            try { v.GetGuidValue(ref k, out g); return true; }
            catch { g = Guid.Empty; return false; }
        }

        // ============================ media root =============================

        /// <summary>Finds the container that holds the media albums.
        ///
        /// The classic layout is &lt;storage&gt;/DCIM/&lt;album folders&gt;.
        /// Measured on iOS 26 it is not: the storage root's children ARE the
        /// album folders, with no DCIM node anywhere. Hardcoding the DCIM name
        /// is therefore a portability trap - DCIM is the preferred but optional
        /// hop, and the storage root is the fallback.</summary>
        static void ResolveMediaRoot(DeviceSession s)
        {
            List<string> storages = EnumChildren(s.Content, DEVICE_OBJECT_ID);
            for (int i = 0; i < storages.Count; i++)
            {
                string storage = storages[i];
                string dcim = null;
                List<string> children = EnumChildren(s.Content, storage);
                for (int k = 0; k < children.Count; k++)
                {
                    ObjInfo child = Describe(s, children[k]);
                    if (string.Equals(child.DisplayName, "DCIM", StringComparison.OrdinalIgnoreCase))
                    {
                        dcim = children[k];
                        break;
                    }
                }

                string root = dcim != null ? dcim : storage;
                List<ObjInfo> albums = DirChildren(s, root);
                // An empty DCIM is a dead end; the albums would then be one
                // level up, so retry against the storage root.
                if (albums.Count == 0 && dcim != null)
                {
                    root = storage;
                    albums = DirChildren(s, root);
                }
                if (albums.Count == 0) continue;

                s.MediaRootId = root;
                s.MediaRootIsDcim = (dcim != null && root == dcim);
                s.Albums = albums;
                return;
            }
        }

        /// <summary>Folder children of a container, with stray files filtered
        /// out. Costs one EnumObjects per child, which is why it is only ever
        /// run over a media root (tens of entries), never over an album
        /// (hundreds).</summary>
        static List<ObjInfo> DirChildren(DeviceSession s, string container)
        {
            List<ObjInfo> found = new List<ObjInfo>();
            List<string> candidates = EnumChildren(s.Content, container);
            for (int i = 0; i < candidates.Count; i++)
            {
                if (!HasChildren(s.Content, candidates[i])) continue;
                ObjInfo o = Describe(s, candidates[i]);
                o.Folder = true;
                found.Add(o);
            }
            found.Sort(delegate (ObjInfo a, ObjInfo b) {
                return string.Compare(b.DisplayName, a.DisplayName, StringComparison.OrdinalIgnoreCase);
            });
            return found;
        }

        /// <summary>Objects under the media root, sorted newest-first. When a
        /// positive cap is supplied, scan newest-named album folders first and
        /// stop early for a provisional first page. The caller follows with an
        /// uncapped pass so folder-name ordering never determines final results.</summary>
        static ObjectCollection CollectObjects(DeviceSession s, int scanCap)
        {
            List<ObjInfo> picked = new List<ObjInfo>();
            bool partial = false;
            for (int i = 0; i < s.Albums.Count; i++)
            {
                List<string> files = EnumChildren(s.Content, s.Albums[i].Id);
                for (int j = 0; j < files.Count; j++)
                {
                    picked.Add(Describe(s, files[j]));
                    if (scanCap > 0 && picked.Count >= scanCap)
                    {
                        partial = true;
                        break;
                    }
                }
                if (partial) break;
            }
            picked.Sort(delegate (ObjInfo a, ObjInfo b) {
                return DateTime.Compare(ParseDate(b.DateCreated), ParseDate(a.DateCreated));
            });
            return new ObjectCollection { Items = picked, Partial = partial };
        }

        // The Apple MTP driver hands back dates as "2026/09/02:15:06:04.000" -
        // a COLON between the date and the time, which no culture parses. A
        // plain DateTime.TryParse returns false for every object, every date
        // collapses to MinValue, and a newest-first sort silently becomes a
        // no-op that merely looks shuffled. The exact formats are tried first
        // for that reason.
        static readonly string[] DATE_FORMATS = {
            "yyyy/MM/dd:HH:mm:ss.fff",
            "yyyy/MM/dd:HH:mm:ss",
            "yyyy-MM-dd:HH:mm:ss",
            "yyyy-MM-ddTHH:mm:ss",
        };

        static DateTime ParseDate(string s)
        {
            if (string.IsNullOrEmpty(s)) return DateTime.MinValue;
            DateTime d;
            if (DateTime.TryParseExact(s, DATE_FORMATS, CultureInfo.InvariantCulture,
                                       DateTimeStyles.None, out d)) return d;
            if (DateTime.TryParse(s, CultureInfo.InvariantCulture,
                                  DateTimeStyles.None, out d)) return d;
            return DateTime.MinValue;
        }

        /// <summary>Re-emits the driver's date in ISO 8601 so the Python side
        /// can use datetime.fromisoformat and never see the colon form.</summary>
        static string IsoDate(string raw)
        {
            DateTime d = ParseDate(raw);
            if (d == DateTime.MinValue) return null;
            return d.ToString("yyyy-MM-ddTHH:mm:ss", CultureInfo.InvariantCulture);
        }

        static string KindOf(ObjInfo o)
        {
            string name = o.DisplayName;
            int dot = name.LastIndexOf('.');
            string ext = dot >= 0 ? name.Substring(dot).ToLowerInvariant() : "";
            if (ext == ".mov" || ext == ".mp4" || ext == ".m4v" || ext == ".avi") return "video";
            return "image";
        }

        // ============================ commands ===============================

        /// <summary>Reads an object's thumbnail resource, i.e. the one whose
        /// byte count is NOT the object's own size. Returns the byte count, or
        /// -1 when the object exposes nothing readable.
        ///
        /// Kept separate from CmdThumbnail so CmdList can fetch a screenful of
        /// thumbnails inside ONE device session. Doing it per process instead
        /// would re-enumerate and reopen the device for every image, which
        /// dominates the cost of building the grid.</summary>
        static long FetchThumbnail(DeviceSession s, ObjInfo target, string path)
        {
            List<ResourceEntry> resources = SupportedResources(s, target.Id);
            if (resources.Count == 0) return -1;
            long lastBytes = -1;
            for (int i = 0; i < resources.Count; i++)
            {
                long written = DrainTo(s, target.Id, resources[i].Key, path);
                bool isOriginal = target.HasSize && written == (long)target.Size;
                if (!isOriginal) return written;
                lastBytes = written;
            }
            // Every resource matched the object size, so there is no separate
            // thumbnail; the caller gets the original and can tell by comparing
            // the byte count itself.
            return lastBytes;
        }

        static int CmdList(string[] args)
        {
            int deviceIndex = ArgInt(args, "--device-index", 0);
            int limit = ArgInt(args, "--limit", 300);
            int scanCap = Math.Max(0, ArgInt(args, "--scan-cap", 0));
            string thumbDir = ArgValue(args, "--thumb-dir");
            int thumbCount = ArgInt(args, "--thumb-count", 0);
            if (thumbDir != null) Directory.CreateDirectory(thumbDir);

            DeviceSession session = Guarded(() => OpenSession(deviceIndex));
            using (session)
            {
                Guarded<object>(() => { ResolveMediaRoot(session); return null; });
                if (session.MediaRootId == null)
                    throw new HelperException("no_media", 3, "no media container found on the device");

                ObjectCollection collection = Guarded(() => CollectObjects(session, scanCap));
                List<ObjInfo> objects = collection.Items;
                int total = objects.Count;
                if (limit > 0 && objects.Count > limit) objects = objects.GetRange(0, limit);

                // Thumbnails are fetched before the JSON is written, in the
                // same session, for at most thumbCount of the returned items.
                string[] thumbs = new string[objects.Count];
                long[] thumbBytes = new long[objects.Count];
                if (thumbDir != null && thumbCount > 0)
                {
                    int bound = Math.Min(thumbCount, objects.Count);
                    for (int i = 0; i < bound; i++)
                    {
                        string path = Path.Combine(thumbDir, "thumb-" + i + ".jpg");
                        try
                        {
                            long written = FetchThumbnail(session, objects[i], path);
                            if (written > 0) { thumbs[i] = path; thumbBytes[i] = written; }
                        }
                        catch (Exception ex)
                        {
                            // One unreadable object must not sink the whole
                            // listing; the caller sees it as "no thumbnail".
                            Console.Error.WriteLine("thumbnail failed for item " + i + ": " + Describe(ex));
                        }
                    }
                }

                Json j = new Json();
                j.Obj()
                    .Field("ok", true)
                    .Field("build", BUILD)
                    .Field("device_id", session.Info.Id)
                    .Field("device_name", session.Info.FriendlyName)
                    .Field("media_root_is_dcim", session.MediaRootIsDcim)
                    .Field("album_count", session.Albums.Count)
                    .Field("partial", collection.Partial)
                    .Field("total", total);
                j.ArrayField("items");
                for (int index = 0; index < objects.Count; index++)
                {
                    ObjInfo o = objects[index];
                    Json item = new Json();
                    item.Obj()
                        .Field("object_id", o.Id)
                        .Field("name", o.DisplayName);
                    if (o.PersistentId != null) item.Field("persistent_id", o.PersistentId);
                    else item.FieldNull("persistent_id");
                    item.Field("kind", KindOf(o))
                        .Field("size", o.HasSize ? (long)o.Size : 0);
                    string created = IsoDate(o.DateCreated);
                    if (created != null) item.Field("created", created); else item.FieldNull("created");
                    string modified = IsoDate(o.DateModified);
                    if (modified != null) item.Field("modified", modified); else item.FieldNull("modified");
                    if (o.HasContentType) item.Field("content_type", o.ContentType.ToString("D"));
                    else item.FieldNull("content_type");
                    // is_original=true means the device offered no separate
                    // thumbnail and this file is the full image.
                    bool thumbnailIsOriginal = thumbs[index] != null
                        && o.HasSize && thumbBytes[index] == (long)o.Size;
                    if (thumbs[index] != null) item.Field("thumbnail", thumbs[index]);
                    else item.FieldNull("thumbnail");
                    item.Field("thumbnail_is_original", thumbnailIsOriginal);
                    item.End();
                    j.Item(item);
                }
                j.EndArray().End();
                Console.Out.WriteLine(j.ToString());
                Console.Out.Flush();
            }
            return 0;
        }

        /// <summary>Resolves a caller-supplied object reference to a live WPD
        /// object id.
        ///
        /// WPD object ids are session-scoped: they are only meaningful while
        /// the device stays open, and the Apple driver renumbers them on
        /// reconnect. The caller therefore passes both the id it saw and the
        /// persistent unique id, and the persistent one is the fallback when
        /// the session id no longer resolves.</summary>
        static ObjInfo ResolveObject(DeviceSession s, string objectId, string persistentId)
        {
            if (!string.IsNullOrEmpty(objectId))
            {
                try
                {
                    ObjInfo direct = Describe(s, objectId);
                    if (direct.HasSize || direct.Name.Length > 0) return direct;
                }
                catch
                {
                    // Falls through to the persistent-id walk below.
                }
            }
            if (string.IsNullOrEmpty(persistentId))
                throw new HelperException("object_not_found", 5, "object not found: " + objectId);

            ResolveMediaRoot(s);
            if (s.MediaRootId == null)
                throw new HelperException("no_media", 3, "no media container found on the device");

            for (int i = 0; i < s.Albums.Count; i++)
            {
                List<string> files = EnumChildren(s.Content, s.Albums[i].Id);
                for (int j = 0; j < files.Count; j++)
                {
                    ObjInfo o = Describe(s, files[j]);
                    if (o.PersistentId != null && o.PersistentId == persistentId) return o;
                }
            }
            throw new HelperException("object_not_found", 5, "persistent id not found: " + persistentId);
        }

        internal sealed class ResourceEntry
        {
            public int Index;
            public _tagpropertykey Key;
        }

        static List<ResourceEntry> SupportedResources(DeviceSession s, string objectId)
        {
            List<ResourceEntry> result = new List<ResourceEntry>();
            IPortableDeviceKeyCollection keys = null;
            try
            {
                s.Resources.GetSupportedResources(objectId, out keys);
                if (keys == null) return result;
                uint count = 0;
                keys.GetCount(ref count);
                for (uint i = 0; i < count; i++)
                {
                    _tagpropertykey key = new _tagpropertykey();
                    keys.GetAt(i, ref key);
                    ResourceEntry e = new ResourceEntry();
                    e.Index = (int)i;
                    e.Key = key;
                    result.Add(e);
                }
            }
            finally
            {
                if (keys != null) { try { Marshal.FinalReleaseComObject(keys); } catch { } }
            }
            return result;
        }

        static long DrainTo(DeviceSession s, string objectId, _tagpropertykey key, string path)
        {
            IStream raw = null;
            ComIStream stream = null;
            try
            {
                uint optimal = 0;
                _tagpropertykey k = key;
                s.Resources.GetStream(objectId, ref k, STREAM_READ, ref optimal, out raw);
                stream = (ComIStream)(object)raw;
                return Drain(stream, path);
            }
            finally
            {
                // The Apple MTP driver wedges on later GetStream calls when a
                // stream is left alive; release the RCW immediately.
                if (stream != null) { try { Marshal.FinalReleaseComObject(stream); } catch { } }
                else if (raw != null) { try { Marshal.FinalReleaseComObject(raw); } catch { } }
            }
        }

        static long Drain(ComIStream src, string dest)
        {
            byte[] buf = new byte[BUFFER_BYTES];
            IntPtr readPtr = Marshal.AllocCoTaskMem(4);
            long total = 0;
            try
            {
                using (FileStream fs = new FileStream(dest, FileMode.Create, FileAccess.Write,
                                                      FileShare.None, BUFFER_BYTES))
                {
                    while (true)
                    {
                        src.Read(buf, buf.Length, readPtr);
                        int got = Marshal.ReadInt32(readPtr);
                        if (got <= 0) break;
                        fs.Write(buf, 0, got);
                        total += got;
                    }
                    fs.Flush(true);
                }
            }
            finally
            {
                Marshal.FreeCoTaskMem(readPtr);
            }
            return total;
        }

        static void EnsureParent(string path)
        {
            string dir = Path.GetDirectoryName(Path.GetFullPath(path));
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        }

        static int CmdRead(string[] args)
        {
            int deviceIndex = ArgInt(args, "--device-index", 0);
            string outPath = RequireArg(args, "--out");
            string objectId = ArgValue(args, "--object");
            string persistentId = ArgValue(args, "--persistent");
            if (string.IsNullOrEmpty(objectId) && string.IsNullOrEmpty(persistentId))
                throw new HelperException("usage", 64, "read needs --object or --persistent");
            EnsureParent(outPath);

            using (DeviceSession session = Guarded(() => OpenSession(deviceIndex)))
            {
                ObjInfo target = Guarded(() => ResolveObject(session, objectId, persistentId));
                List<ResourceEntry> resources = Guarded(() => SupportedResources(session, target.Id));
                if (resources.Count == 0)
                    throw new HelperException("read_failed", 6, "object exposes no readable resource");

                // The original is the resource whose byte count agrees with
                // WPD_OBJECT_SIZE. Both of an iOS photo's resources (original
                // and JPEG thumbnail) come back in the same shape, so the size
                // is the only reliable discriminator; reading the small one
                // first costs a few kilobytes when the order is reversed.
                string temp = outPath + ".part";
                long bestBytes = -1;
                int bestIndex = -1;
                int lastDrained = -1;
                for (int i = 0; i < resources.Count; i++)
                {
                    try
                    {
                        long written = DrainTo(session, target.Id, resources[i].Key, temp);
                        lastDrained = resources[i].Index;
                        if (target.HasSize && written == (long)target.Size)
                        {
                            bestBytes = written;
                            bestIndex = lastDrained;
                            break;
                        }
                        if (written > bestBytes)
                        {
                            bestBytes = written;
                            bestIndex = lastDrained;
                        }
                    }
                    catch (Exception ex)
                    {
                        if (IsAccessDenied(ex))
                            throw new HelperException("access_denied", 4, Describe(ex));
                    }
                }
                if (bestIndex < 0)
                    throw new HelperException("read_failed", 6, "every resource read failed");

                // Re-read the winner when it was not the last one drained: the
                // temp file currently holds whichever resource finished last,
                // which is not the same thing once the loop breaks early.
                if (bestIndex != lastDrained)
                {
                    for (int i = 0; i < resources.Count; i++)
                    {
                        if (resources[i].Index != bestIndex) continue;
                        bestBytes = DrainTo(session, target.Id, resources[i].Key, temp);
                        break;
                    }
                }

                if (File.Exists(outPath)) File.Delete(outPath);
                File.Move(temp, outPath);
                bool sizeMatches = !target.HasSize || bestBytes == (long)target.Size;

                Json j = new Json();
                j.Obj().Field("ok", true).Field("build", BUILD)
                    .Field("path", outPath)
                    .Field("bytes", bestBytes)
                    .Field("resource_index", bestIndex)
                    .Field("resource_count", resources.Count)
                    .Field("reported_size", target.HasSize ? (long)target.Size : 0)
                    .Field("size_match", sizeMatches)
                    // read 挑资源的标准就是"字节数与对象声明的大小一致"，所以
                    // sizeMatches 成立即代表拿到的就是原图。跟 thumbnail 用同一
                    // 个判据，让 is_original 在两条路径上含义一致——早先只有
                    // thumbnail 发这个字段，read 的 JSON 里缺它，调用方读到的
                    // 永远是默认的 false。
                    .Field("is_original", sizeMatches)
                    .End();
                Console.Out.WriteLine(j.ToString());
                Console.Out.Flush();
            }
            return 0;
        }

        static int CmdThumbnail(string[] args)
        {
            int deviceIndex = ArgInt(args, "--device-index", 0);
            string outPath = RequireArg(args, "--out");
            string objectId = ArgValue(args, "--object");
            string persistentId = ArgValue(args, "--persistent");
            if (string.IsNullOrEmpty(objectId) && string.IsNullOrEmpty(persistentId))
                throw new HelperException("usage", 64, "thumbnail needs --object or --persistent");
            EnsureParent(outPath);

            using (DeviceSession session = Guarded(() => OpenSession(deviceIndex)))
            {
                ObjInfo target = Guarded(() => ResolveObject(session, objectId, persistentId));
                List<ResourceEntry> resources = Guarded(() => SupportedResources(session, target.Id));
                if (resources.Count == 0)
                    throw new HelperException("read_failed", 6, "object exposes no readable resource");

                string temp = outPath + ".part";
                long bestBytes = FetchThumbnail(session, target, temp);
                if (bestBytes < 0)
                    throw new HelperException("read_failed", 6, "object exposes no readable resource");

                if (File.Exists(outPath)) File.Delete(outPath);
                File.Move(temp, outPath);

                Json j = new Json();
                j.Obj().Field("ok", true).Field("build", BUILD)
                    .Field("path", outPath)
                    .Field("bytes", bestBytes)
                    .Field("resource_count", resources.Count)
                    .Field("is_original", target.HasSize && bestBytes == (long)target.Size)
                    .End();
                Console.Out.WriteLine(j.ToString());
                Console.Out.Flush();
            }
            return 0;
        }

        static int CmdResources(string[] args)
        {
            int deviceIndex = ArgInt(args, "--device-index", 0);
            string objectId = ArgValue(args, "--object");
            string persistentId = ArgValue(args, "--persistent");
            if (string.IsNullOrEmpty(objectId) && string.IsNullOrEmpty(persistentId))
                throw new HelperException("usage", 64, "resources needs --object or --persistent");

            using (DeviceSession session = Guarded(() => OpenSession(deviceIndex)))
            {
                ObjInfo target = Guarded(() => ResolveObject(session, objectId, persistentId));
                List<ResourceEntry> resources = Guarded(() => SupportedResources(session, target.Id));

                Json j = new Json();
                j.Obj().Field("ok", true).Field("build", BUILD)
                    .Field("object_id", target.Id)
                    .Field("reported_size", target.HasSize ? (long)target.Size : 0)
                    .Field("resource_count", resources.Count);
                j.ArrayField("resources");
                foreach (ResourceEntry r in resources)
                {
                    Json item = new Json();
                    item.Obj()
                        .Field("index", r.Index)
                        .Field("fmtid", r.Key.fmtid.ToString("B").ToUpperInvariant())
                        .Field("pid", (long)r.Key.pid)
                        .End();
                    j.Item(item);
                }
                j.EndArray().End();
                Console.Out.WriteLine(j.ToString());
                Console.Out.Flush();
            }
            return 0;
        }
    }
}
