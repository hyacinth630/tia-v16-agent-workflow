using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text;
using System.Xml.Linq;
using Microsoft.Win32;
using Siemens.Engineering;
using Siemens.Engineering.Hmi;
using Siemens.Engineering.Hmi.Screen;
using Siemens.Engineering.HW;
using Siemens.Engineering.HW.Features;

namespace TiaV16HmiScreenImporter
{
    internal class Program
    {
        private static string _engineeringDllPath;

        [STAThread]
        private static int Main(string[] args)
        {
            Console.OutputEncoding = Encoding.UTF8;

            string xmlPath = null;
            string hmiFilter = null;
            string folderPath = "/";
            string backupPath = null;
            string customDll = null;
            int targetPid = 0;
            bool dryRun = false;

            for (int i = 0; i < args.Length; i++)
            {
                string arg = args[i];
                if (arg == "--xml" && i + 1 < args.Length) xmlPath = args[++i];
                else if (arg == "--hmi" && i + 1 < args.Length) hmiFilter = args[++i];
                else if (arg == "--folder" && i + 1 < args.Length) folderPath = args[++i];
                else if (arg == "--backup" && i + 1 < args.Length) backupPath = args[++i];
                else if (arg == "--dll" && i + 1 < args.Length) customDll = args[++i];
                else if (arg == "--pid" && i + 1 < args.Length) int.TryParse(args[++i], out targetPid);
                else if (arg == "--dry-run") dryRun = true;
            }

            if (string.IsNullOrWhiteSpace(xmlPath))
            {
                Console.Error.WriteLine("Usage: ImportHmiScreenV16.exe --xml <screen.xml> [--hmi HMI_RT_1] [--folder /] [--backup <backup.xml>] [--pid <tiaPid>] [--dll <Siemens.Engineering.dll>] [--dry-run]");
                return 2;
            }

            xmlPath = Path.GetFullPath(xmlPath);
            if (!File.Exists(xmlPath))
            {
                Console.Error.WriteLine(string.Format("[ERROR] XML file not found: {0}", xmlPath));
                return 2;
            }

            _engineeringDllPath = LocateEngineeringDll(customDll);
            if (string.IsNullOrEmpty(_engineeringDllPath) || !File.Exists(_engineeringDllPath))
            {
                Console.Error.WriteLine("[ERROR] Could not locate Siemens.Engineering.dll (TIA Portal V16). Pass --dll explicitly.");
                return 3;
            }

            AppDomain.CurrentDomain.AssemblyResolve += ResolveSiemensAssembly;

            try
            {
                return RunImport(xmlPath, hmiFilter, folderPath, backupPath, targetPid, dryRun);
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(string.Format("[ERROR] {0}: {1}", ex.GetType().Name, ex.Message));
                if (ex.InnerException != null)
                {
                    Console.Error.WriteLine(string.Format("[INNER] {0}: {1}", ex.InnerException.GetType().Name, ex.InnerException.Message));
                }
                return 1;
            }
        }

        private static Assembly ResolveSiemensAssembly(object sender, ResolveEventArgs args)
        {
            AssemblyName requested = new AssemblyName(args.Name);
            if (string.Equals(requested.Name, "Siemens.Engineering", StringComparison.OrdinalIgnoreCase))
            {
                return Assembly.LoadFrom(_engineeringDllPath);
            }
            if (string.Equals(requested.Name, "Siemens.Engineering.Hmi", StringComparison.OrdinalIgnoreCase))
            {
                string hmiDll = Path.Combine(Path.GetDirectoryName(_engineeringDllPath), "Siemens.Engineering.Hmi.dll");
                if (File.Exists(hmiDll))
                {
                    return Assembly.LoadFrom(hmiDll);
                }
            }
            return null;
        }

        private static string LocateEngineeringDll(string customDll)
        {
            if (!string.IsNullOrWhiteSpace(customDll) && File.Exists(customDll))
            {
                return Path.GetFullPath(customDll);
            }

            string envLoc = Environment.GetEnvironmentVariable("TiaPortalLocation");
            if (!string.IsNullOrWhiteSpace(envLoc))
            {
                string envDll = Path.Combine(envLoc.Trim(), "PublicAPI", "V16", "Siemens.Engineering.dll");
                if (File.Exists(envDll)) return Path.GetFullPath(envDll);
            }

            foreach (RegistryView view in new[] { RegistryView.Registry64, RegistryView.Registry32 })
            {
                try
                {
                    using (RegistryKey baseKey = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, view))
                    using (RegistryKey key = baseKey.OpenSubKey(@"SOFTWARE\Siemens\Automation\Openness\16.0\PublicAPI\16.0.0.0"))
                    {
                        if (key != null)
                        {
                            object val = key.GetValue("Siemens.Engineering");
                            if (val != null && File.Exists(val.ToString()))
                            {
                                return val.ToString();
                            }
                        }
                    }
                }
                catch
                {
                }

                try
                {
                    using (RegistryKey baseKey = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, view))
                    using (RegistryKey key = baseKey.OpenSubKey(@"SOFTWARE\Siemens\Automation\_InstalledSW\TIAP16\Global"))
                    {
                        if (key != null)
                        {
                            object val = key.GetValue("Path");
                            if (val != null)
                            {
                                string regDll = Path.Combine(val.ToString(), "PublicAPI", "V16", "Siemens.Engineering.dll");
                                if (File.Exists(regDll)) return regDll;
                            }
                        }
                    }
                }
                catch
                {
                }
            }

            string[] candidates = new string[]
            {
                @"C:\Program Files\Siemens\Automation\Portal V16\PublicAPI\V16\Siemens.Engineering.dll",
                @"D:\Program Files\Siemens\Automation\Portal V16\PublicAPI\V16\Siemens.Engineering.dll",
                @"E:\Program Files\Siemens\Automation\Portal V16\PublicAPI\V16\Siemens.Engineering.dll",
                @"F:\Program Files\Siemens\Automation\Portal V16\PublicAPI\V16\Siemens.Engineering.dll"
            };
            foreach (string path in candidates)
            {
                if (File.Exists(path)) return path;
            }
            return null;
        }

        private static void ParseScreenMeta(string xmlFile, out string name, out string width, out string height)
        {
            XDocument doc = XDocument.Load(xmlFile);
            XElement screenElem = doc.Descendants().FirstOrDefault(e => e.Name.LocalName == "Hmi.Screen.Screen");
            if (screenElem == null)
            {
                throw new InvalidOperationException("XML does not contain <Hmi.Screen.Screen>.");
            }
            XElement attrs = screenElem.Elements().FirstOrDefault(e => e.Name.LocalName == "AttributeList");
            if (attrs == null)
            {
                throw new InvalidOperationException("<Hmi.Screen.Screen> is missing <AttributeList>.");
            }
            XElement nameElem = attrs.Elements().FirstOrDefault(e => e.Name.LocalName == "Name");
            XElement widthElem = attrs.Elements().FirstOrDefault(e => e.Name.LocalName == "Width");
            XElement heightElem = attrs.Elements().FirstOrDefault(e => e.Name.LocalName == "Height");

            name = nameElem != null ? nameElem.Value.Trim() : "";
            width = widthElem != null ? widthElem.Value.Trim() : "";
            height = heightElem != null ? heightElem.Value.Trim() : "";
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static int RunImport(string xmlPath, string hmiFilter, string folderPath, string backupPath, int targetPid, bool dryRun)
        {
            string incomingName, incomingWidth, incomingHeight;
            ParseScreenMeta(xmlPath, out incomingName, out incomingWidth, out incomingHeight);

            if (string.IsNullOrEmpty(incomingWidth) || string.IsNullOrEmpty(incomingHeight))
            {
                Console.Error.WriteLine("[ERROR] Incoming XML is missing <Width> or <Height>.");
                return 4;
            }
            Console.WriteLine(string.Format("[INFO] Incoming XML: Name='{0}', Size={1}x{2}", incomingName, incomingWidth, incomingHeight));

            IList<TiaPortalProcess> processes = TiaPortal.GetProcesses();
            if (processes == null || processes.Count == 0)
            {
                Console.Error.WriteLine("[ERROR] No running TIA Portal V16 process found.");
                return 5;
            }

            TiaPortalProcess selectedProc = null;
            if (targetPid > 0)
            {
                selectedProc = processes.FirstOrDefault(p => p.Id == targetPid);
            }
            else
            {
                selectedProc = processes.FirstOrDefault(p => p.ProjectPath != null) ?? processes[0];
            }

            if (selectedProc == null)
            {
                Console.Error.WriteLine(string.Format("[ERROR] TIA Portal process PID {0} not found.", targetPid));
                return 5;
            }

            Console.WriteLine(string.Format("[INFO] Attaching to TIA Portal PID={0}, Project='{1}' ...",
                selectedProc.Id, selectedProc.ProjectPath != null ? selectedProc.ProjectPath.FullName : "(none)"));

            using (TiaPortal tia = selectedProc.Attach())
            {
                Project project = tia.Projects.FirstOrDefault();
                if (project == null)
                {
                    Console.Error.WriteLine("[ERROR] Attached TIA Portal instance has no open project.");
                    return 6;
                }

                List<Tuple<string, HmiTarget>> hmiTargets = new List<Tuple<string, HmiTarget>>();
                CollectHmiTargets(project.Devices, project.DeviceGroups, hmiTargets);

                if (hmiTargets.Count == 0)
                {
                    Console.Error.WriteLine("[ERROR] No Classic HmiTarget found in open project.");
                    return 7;
                }

                Tuple<string, HmiTarget> matched = null;
                if (!string.IsNullOrWhiteSpace(hmiFilter))
                {
                    matched = hmiTargets.FirstOrDefault(t =>
                        string.Equals(t.Item1, hmiFilter, StringComparison.OrdinalIgnoreCase) ||
                        string.Equals(t.Item2.Name, hmiFilter, StringComparison.OrdinalIgnoreCase));
                }
                else
                {
                    matched = hmiTargets[0];
                }

                if (matched == null)
                {
                    Console.Error.WriteLine(string.Format("[ERROR] HmiTarget '{0}' not found.", hmiFilter));
                    return 7;
                }

                HmiTarget hmi = matched.Item2;
                Console.WriteLine(string.Format("[INFO] Target HMI: Device='{0}', Software='{1}'", matched.Item1, hmi.Name));

                ScreenFolder targetFolder = ResolveScreenFolder(hmi.ScreenFolder, folderPath);
                if (targetFolder == null)
                {
                    Console.Error.WriteLine(string.Format("[ERROR] Screen folder '{0}' not found.", folderPath));
                    return 8;
                }

                Screen existingTarget = !string.IsNullOrEmpty(incomingName) ? targetFolder.Screens.Find(incomingName) : null;
                Screen refScreen = existingTarget ?? targetFolder.Screens.FirstOrDefault() ?? hmi.ScreenFolder.Screens.FirstOrDefault();

                if (refScreen == null)
                {
                    Console.Error.WriteLine("[ERROR] No existing screen in HMI project to verify panel resolution against. Create at least one blank screen in TIA Portal first.");
                    return 9;
                }

                string tempRefFile = Path.Combine(Path.GetTempPath(), "tia_size_probe_" + Guid.NewGuid().ToString("N") + ".xml");
                string panelName, panelWidth, panelHeight;
                try
                {
                    refScreen.Export(new FileInfo(tempRefFile), ExportOptions.WithDefaults);
                    ParseScreenMeta(tempRefFile, out panelName, out panelWidth, out panelHeight);
                }
                finally
                {
                    if (File.Exists(tempRefFile))
                    {
                        try { File.Delete(tempRefFile); } catch { }
                    }
                }

                Console.WriteLine(string.Format("[INFO] Verified panel size from existing screen '{0}': {1}x{2}", panelName, panelWidth, panelHeight));

                if (incomingWidth != panelWidth || incomingHeight != panelHeight)
                {
                    Console.Error.WriteLine(string.Format("[ABORT] Size mismatch! Incoming={0}x{1}, Panel={2}x{3}. Import blocked to prevent TIA Portal crash.",
                        incomingWidth, incomingHeight, panelWidth, panelHeight));
                    return 10;
                }

                if (!string.IsNullOrWhiteSpace(backupPath) && existingTarget != null)
                {
                    string fullBackup = Path.GetFullPath(backupPath);
                    string backupDir = Path.GetDirectoryName(fullBackup);
                    if (!string.IsNullOrEmpty(backupDir) && !Directory.Exists(backupDir))
                    {
                        Directory.CreateDirectory(backupDir);
                    }
                    if (File.Exists(fullBackup))
                    {
                        File.Delete(fullBackup);
                    }
                    existingTarget.Export(new FileInfo(fullBackup), ExportOptions.WithDefaults);
                    Console.WriteLine(string.Format("[INFO] Backed up existing screen '{0}' to: {1}", existingTarget.Name, fullBackup));
                }

                if (dryRun)
                {
                    Console.WriteLine("[DRY-RUN] Preconditions and resolution check PASSED. Skipping actual Import.");
                    return 0;
                }

                targetFolder.Screens.Import(new FileInfo(xmlPath), ImportOptions.Override);
                Console.WriteLine(string.Format("[OK] Successfully imported screen '{0}' ({1}x{2}) with ImportOptions.Override. Project was NOT auto-saved.",
                    incomingName, incomingWidth, incomingHeight));
                return 0;
            }
        }

        private static ScreenFolder ResolveScreenFolder(ScreenFolder root, string folderPath)
        {
            if (string.IsNullOrWhiteSpace(folderPath) || folderPath.Trim() == "/")
            {
                return root;
            }
            ScreenFolder current = root;
            string[] parts = folderPath.Replace('\\', '/').Split(new char[] { '/' }, StringSplitOptions.RemoveEmptyEntries);
            foreach (string part in parts)
            {
                ScreenUserFolder next = current.Folders.Find(part);
                if (next == null) return null;
                current = next;
            }
            return current;
        }

        private static void CollectHmiTargets(DeviceComposition devices, DeviceUserGroupComposition groups, List<Tuple<string, HmiTarget>> results)
        {
            foreach (Device dev in devices)
            {
                CollectHmiFromItems(dev.Name, dev.DeviceItems, results);
            }
            foreach (DeviceUserGroup grp in groups)
            {
                CollectHmiTargets(grp.Devices, grp.Groups, results);
            }
        }

        private static void CollectHmiFromItems(string deviceName, DeviceItemComposition items, List<Tuple<string, HmiTarget>> results)
        {
            foreach (DeviceItem item in items)
            {
                SoftwareContainer container = item.GetService<SoftwareContainer>();
                if (container != null)
                {
                    HmiTarget hmi = container.Software as HmiTarget;
                    if (hmi != null)
                    {
                        results.Add(Tuple.Create(deviceName, hmi));
                    }
                }
                if (item.DeviceItems != null && item.DeviceItems.Count > 0)
                {
                    CollectHmiFromItems(deviceName, item.DeviceItems, results);
                }
            }
        }
    }
}
