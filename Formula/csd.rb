class Csd < Formula
  desc "Track project requirements, decisions, and verification evidence in Git"
  homepage "https://github.com/J0rgw/CSD"
  url "https://github.com/J0rgw/CSD/releases/download/v0.1.1/CSD-v0.1.1.zip"
  sha256 "4f8ac9f1793aabff71259ff688f8e4afc36a65d8a33d44ba44026f8130873ec8"

  depends_on "python@3.14"

  def install
    libexec.install "csd.py", "PROTOCOL.md"
    python = Formula["python@3.14"].opt_bin/"python3.14"
    (bin/"csd").write <<~SH
      #!/bin/sh
      exec "#{python}" "#{libexec}/csd.py" "$@"
    SH
    (bin/"csd").chmod 0755
  end

  test do
    system "git", "init", "-q", testpath
    system bin/"csd", "init", testpath
    assert_path_exists testpath/".csd/PROTOCOL.md"
    assert_equal 0, JSON.parse(shell_output("#{bin}/csd check --json")).fetch("errors")
  end
end
