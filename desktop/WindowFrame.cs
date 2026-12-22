using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace GuitarHub {

/// <summary>
/// Quita la barra de título y deja lo demás a Windows: sombra, acoplar a los bordes, animaciones y maximizar sin tapar la barra de tareas.
/// Va en C# porque la ventana recibe cientos de mensajes por segundo al moverla; pasarlos por Python la traba.
/// Lo compila desktop\build.ps1. Sin este archivo la app abre igual, con el marco normal.
/// </summary>
public class WindowFrame : NativeWindow
{
    const int WM_SIZE = 0x05, WM_WINDOWPOSCHANGING = 0x46, WM_WINDOWPOSCHANGED = 0x47, WM_NCCALCSIZE = 0x83, WM_NCHITTEST = 0x84, WM_DPICHANGED = 0x2E0;
    const int HTCLIENT = 1, HTTOP = 12, HTTOPLEFT = 13, HTTOPRIGHT = 14;
    const int SWP_NOSIZE = 1, SWP_NOMOVE = 2, FlagsOffset = 32; // posición de «flags» en WINDOWPOS de 64 bits
    const int Edge = 5; // franja superior para agrandar la ventana, en píxeles al 100 %

    [DllImport("user32")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32")] static extern bool IsZoomed(IntPtr h);
    [DllImport("user32")] static extern bool IsIconic(IntPtr h);
    [DllImport("user32")] static extern int GetDpiForWindow(IntPtr h);
    [DllImport("user32")] static extern int GetSystemMetricsForDpi(int index, int dpi);
    [DllImport("dwmapi")] static extern int DwmSetWindowAttribute(IntPtr h, int attribute, ref int value, int size);

    readonly Form form;
    bool parked, restoring; // maximizada o minimizada · volviendo a su tamaño

    public WindowFrame(Form form, int background, int border)
    {
        this.form = form;
        AssignHandle(form.Handle);
        form.HandleDestroyed += delegate { ReleaseHandle(); };
        int round = 2;
        DwmSetWindowAttribute(Handle, 33, ref round, 4);
        DwmSetWindowAttribute(Handle, 34, ref border, 4);
        DwmSetWindowAttribute(Handle, 35, ref background, 4);
        SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0, 0x37); // recalcula el marco sin mover, activar ni cambiar el orden
        Fit();
    }

    int Scaled(int pixels) { return pixels * GetDpiForWindow(Handle) / 96; }

    void Fit()
    {
        var pad = new Padding(0, IsZoomed(Handle) ? 0 : Scaled(Edge), 0, 0);
        if (form.Padding != pad) form.Padding = pad;
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
        {
            int top = Marshal.ReadInt32(m.LParam, 4);
            base.WndProc(ref m);
            if (IsZoomed(Handle)) // maximizada, Windows la deja más grande que la pantalla por el ancho del borde
            {
                int dpi = GetDpiForWindow(Handle);
                top += GetSystemMetricsForDpi(33, dpi) + GetSystemMetricsForDpi(92, dpi);
            }
            Marshal.WriteInt32(m.LParam, 4, top);
            m.Result = IntPtr.Zero;
            return;
        }
        // Al restaurar, Windows ya devuelve la medida correcta; WinForms la recalcula sumando la barra que quitamos y la ventana crecería cada vez.
        if (m.Msg == WM_WINDOWPOSCHANGING && restoring)
            Marshal.WriteInt32(m.LParam, FlagsOffset, Marshal.ReadInt32(m.LParam, FlagsOffset) | SWP_NOSIZE | SWP_NOMOVE);
        if (m.Msg == WM_WINDOWPOSCHANGED && !restoring)
        {
            bool now = IsZoomed(Handle) || IsIconic(Handle);
            restoring = parked && !now;
            parked = now;
            try { base.WndProc(ref m); } finally { restoring = false; }
            return;
        }
        base.WndProc(ref m);
        if (m.Msg == WM_NCHITTEST && m.Result == (IntPtr)HTCLIENT && !IsZoomed(Handle))
        {
            long at = m.LParam.ToInt64();
            Point p = form.PointToClient(new Point((short)(at & 0xFFFF), (short)((at >> 16) & 0xFFFF)));
            int corner = Scaled(12);
            if (p.Y < Scaled(Edge))
                m.Result = (IntPtr)(p.X < corner ? HTTOPLEFT : p.X >= form.ClientSize.Width - corner ? HTTOPRIGHT : HTTOP);
        }
        else if (m.Msg == WM_SIZE || m.Msg == WM_DPICHANGED) Fit();
    }
}

}
