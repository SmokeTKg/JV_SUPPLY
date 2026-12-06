// Solo gestión del árbol hijo creado aquí. No abre procesos por PID externo.
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;

namespace JVSupply.Windows {
    public sealed class OwnedJob : IDisposable {
        IntPtr job = IntPtr.Zero, process = IntPtr.Zero;
        public uint ProcessId { get; private set; }
        [StructLayout(LayoutKind.Sequential)] struct Limits {
            public long processTime, jobTime;
            public uint flags;
            public UIntPtr minWorking, maxWorking;
            public uint activeLimit;
            public UIntPtr affinity;
            public uint priority, scheduling;
        }
        [StructLayout(LayoutKind.Sequential)] struct Io {
            public ulong readOps, writeOps, otherOps, readBytes, writeBytes, otherBytes;
        }
        [StructLayout(LayoutKind.Sequential)] struct Extended {
            public Limits basic;
            public Io io;
            public UIntPtr processMemory, jobMemory, peakProcess, peakJob;
        }
        [StructLayout(LayoutKind.Sequential)] struct Accounting {
            public long user, kernel, periodUser, periodKernel;
            public uint pageFaults, totalProcesses, activeProcesses, terminated;
        }
        [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)] struct Startup {
            public int cb;
            public string reserved, desktop, title;
            public uint x,y,width,height,xChars,yChars,fill,flags;
            public ushort show, reservedSize;
            public IntPtr reservedPointer, input, output, error;
        }
        [StructLayout(LayoutKind.Sequential)] struct ProcessInfo {
            public IntPtr process, thread;
            public uint pid, tid;
        }
        [StructLayout(LayoutKind.Sequential)] struct Security {
            public int length;
            public IntPtr descriptor;
            [MarshalAs(UnmanagedType.Bool)] public bool inherit;
        }
        [DllImport("kernel32.dll",SetLastError=true)] static extern IntPtr CreateJobObject(IntPtr attributes,string name);
        [DllImport("kernel32.dll",SetLastError=true)] static extern bool SetInformationJobObject(IntPtr job,int type,ref Extended info,int size);
        [DllImport("kernel32.dll",SetLastError=true)] static extern bool QueryInformationJobObject(IntPtr job,int type,out Accounting info,int size,IntPtr returned);
        [DllImport("kernel32.dll",SetLastError=true)] static extern bool AssignProcessToJobObject(IntPtr job,IntPtr process);
        [DllImport("kernel32.dll",SetLastError=true)] static extern bool TerminateJobObject(IntPtr job,uint code);
        [DllImport("kernel32.dll",SetLastError=true)] static extern bool TerminateProcess(IntPtr process,uint code);
        [DllImport("kernel32.dll",SetLastError=true)] static extern bool CloseHandle(IntPtr handle);
        [DllImport("kernel32.dll",SetLastError=true)] static extern uint ResumeThread(IntPtr thread);
        [DllImport("kernel32.dll",SetLastError=true)] static extern uint WaitForSingleObject(IntPtr handle,uint milliseconds);
        [DllImport("kernel32.dll",SetLastError=true)] static extern bool GetExitCodeProcess(IntPtr process,out uint code);
        [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] static extern IntPtr CreateFileW(string name,uint access,uint share,ref Security security,uint mode,uint flags,IntPtr template);
        [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] static extern bool CreateProcessW(string application,StringBuilder command,IntPtr processAttributes,IntPtr threadAttributes,bool inherit,uint flags,IntPtr environment,string directory,ref Startup startup,out ProcessInfo info);

        public static OwnedJob Start(string executable,string arguments,string directory) {
            var owner = new OwnedJob();
            IntPtr sink = new IntPtr(-1);
            ProcessInfo info = new ProcessInfo();
            bool created = false, assigned = false;
            try {
                owner.job = CreateJobObject(IntPtr.Zero,null);
                if (owner.job == IntPtr.Zero) throw new Win32Exception();
                var limits = new Extended();
                limits.basic.flags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if (!SetInformationJobObject(owner.job,9,ref limits,Marshal.SizeOf(typeof(Extended)))) throw new Win32Exception();
                var security = new Security { length=Marshal.SizeOf(typeof(Security)), inherit=true };
                sink = CreateFileW("NUL",0xC0000000,3,ref security,3,0x80,IntPtr.Zero);
                if (sink == new IntPtr(-1)) throw new Win32Exception();
                var startup = new Startup { cb=Marshal.SizeOf(typeof(Startup)), flags=0x100, input=sink, output=sink, error=sink };
                // Arrancar suspendido: ningún descendiente puede escapar antes de asignar el Job.
                if (!CreateProcessW(executable,new StringBuilder("\""+executable+"\" "+arguments),IntPtr.Zero,IntPtr.Zero,true,0x08000004,IntPtr.Zero,directory,ref startup,out info)) throw new Win32Exception();
                created = true;
                owner.process = info.process;
                owner.ProcessId = info.pid;
                if (!AssignProcessToJobObject(owner.job,info.process)) throw new Win32Exception();
                assigned = true;
                if (ResumeThread(info.thread) == UInt32.MaxValue) throw new Win32Exception();
                return owner;
            } catch {
                // Únicamente el hijo propio recién creado; nunca un PID encontrado en el sistema.
                if (created && !assigned) TerminateProcess(info.process,1);
                owner.Dispose();
                throw;
            } finally {
                if (info.thread != IntPtr.Zero) CloseHandle(info.thread);
                if (sink != new IntPtr(-1)) CloseHandle(sink);
            }
        }
        public bool Active {
            get {
                if (job == IntPtr.Zero) return false;
                Accounting info;
                if (!QueryInformationJobObject(job,1,out info,Marshal.SizeOf(typeof(Accounting)),IntPtr.Zero)) throw new Win32Exception();
                return info.activeProcesses != 0;
            }
        }
        public uint ExitCode {
            get { uint code; if (!GetExitCodeProcess(process,out code)) throw new Win32Exception(); return code; }
        }
        public void Wait(int milliseconds) {
            if (WaitForSingleObject(process,(uint)milliseconds) == UInt32.MaxValue) throw new Win32Exception();
        }
        public void Stop() {
            if (job == IntPtr.Zero) return;
            if (Active && !TerminateJobObject(job,1)) throw new Win32Exception();
            var until = DateTime.UtcNow.AddSeconds(10);
            while (Active) {
                if (DateTime.UtcNow > until) throw new TimeoutException("owned_job_stop_timeout");
                System.Threading.Thread.Sleep(20);
            }
        }
        public void Dispose() {
            if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
            if (process != IntPtr.Zero) { CloseHandle(process); process = IntPtr.Zero; }
        }
    }
}
