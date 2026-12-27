// 原生桌面程序图标。各尺寸重新绘制朝阳与山脊。
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;

class DawnIcon {
    static byte[] Draw(int size) {
        using (Bitmap bmp = new Bitmap(size, size))
        using (Graphics g = Graphics.FromImage(bmp))
        using (GraphicsPath page = new GraphicsPath())
        using (SolidBrush red = new SolidBrush(Color.FromArgb(181, 47, 25)))
        using (SolidBrush paper = new SolidBrush(Color.FromArgb(255, 247, 229)))
        using (MemoryStream buffer = new MemoryStream()) {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.ScaleTransform(size / 256f, size / 256f);
            page.AddArc(6,6,86,86,180,90);
            page.AddArc(164,6,86,86,270,90);
            page.AddArc(164,164,86,86,0,90);
            page.AddArc(6,164,86,86,90,90);
            page.CloseFigure();
            g.FillPath(red, page);
            g.FillEllipse(paper,83,42,90,90);
            g.FillPolygon(red,new Point[] {new Point(20,155),new Point(103,100),new Point(142,128),new Point(191,92),new Point(236,148),new Point(236,206),new Point(20,206)});
            g.FillPolygon(paper,new Point[] {new Point(26,177),new Point(103,116),new Point(137,141),new Point(185,111),new Point(230,164),new Point(184,135),new Point(100,195),new Point(129,157),new Point(102,141)});
            g.FillRectangle(paper,61,200,134,10);
            bmp.Save(buffer, ImageFormat.Png);
            return buffer.ToArray();
        }
    }
    static void Main(string[] args) {
        int[] sizes = {16,24,32,48,64,128,256};
        using (BinaryWriter file = new BinaryWriter(File.Create(args[0]))) {
            file.Write((short)0);
            file.Write((short)1);
            file.Write((short)sizes.Length);
            int offset = 6 + 16 * sizes.Length;
            MemoryStream images = new MemoryStream();
            foreach (int size in sizes) {
                byte[] data = Draw(size);
                file.Write((byte)size); file.Write((byte)size);
                file.Write((short)0); file.Write((short)1); file.Write((short)32);
                file.Write(data.Length); file.Write(offset);
                images.Write(data,0,data.Length); offset += data.Length;
            }
            file.Write(images.ToArray());
        }
    }
}
