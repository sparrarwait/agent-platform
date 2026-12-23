import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import oracle.apexlang.core.APEXLangCompiler;

/** Turns the APEXlang source in a folder into the SQL that installs it. Used by build-reporting-app.sh. */
public class CompileReportingApp {
    public static void main(String[] args) throws Exception {
        Path root = Path.of(args[0]);
        var bytes = new ByteArrayOutputStream();
        // Sorted, so the same source always gives the same SQL.
        try (var zip = new ZipOutputStream(bytes); var files = Files.walk(root)) {
            for (Path file : files.filter(Files::isRegularFile).sorted().toList()) {
                zip.putNextEntry(new ZipEntry(root.relativize(file).toString()));
                zip.write(Files.readAllBytes(file));
            }
        }
        String sql = APEXLangCompiler.getInstance(args[1])
            .compile(new ByteArrayInputStream(bytes.toByteArray())).getPlsqlOutput();
        if (sql == null || sql.isBlank()) throw new IllegalStateException("the compiler gave no SQL");
        System.out.print(sql);
    }
}
