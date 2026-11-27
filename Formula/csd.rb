class Csd < Formula
  desc "Track project requirements, decisions, and verification evidence in Git"
  homepage "https://github.com/J0rgw/CSD"
  url "https://github.com/J0rgw/CSD/releases/download/v0.1.0/CSD-v0.1.0.zip"
  sha256 "b8093b62eb75f39e0c273c79a1f6f8a8799ddbaddd96359dd451ff62bc44c491"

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
