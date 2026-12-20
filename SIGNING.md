# Code signing policy

Read on Cue has applied to the [SignPath Foundation](https://signpath.org/) for free signing of future Windows installers. **Windows installers through 1.10.1 are unsigned.** Check the [release notes](https://github.com/Abbas288/readoncue/releases) for the status of each download.

Once approved, releases signed under this program will carry the following credit.

> Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/)

[Abbas288](https://github.com/Abbas288) is the sole committer, reviewer and signing approver. External contributions require maintainer review. Each signing request requires manual approval. The workflow can submit only the outer Windows installer built from `main` on a GitHub-hosted runner. It cannot publish a release or change the repository.

## What a signature means

Authenticode lets Windows identify the certificate publisher and check the integrity of the signed file. [Microsoft SmartScreen](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation) can still warn about a new download. Self-signed certificates do not establish trust on other computers. A SHA-256 checksum alone does not identify a publisher.

The [SignPath Foundation](https://signpath.org/terms) offers free signing to approved open-source projects. The certificate identifies SignPath Foundation as publisher. Git commits and releases remain attributed to the project maintainer. The workflow does not sign the embedded applications, uninstaller or third-party downloads.

[Microsoft Store distribution](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options) is a separate option. Microsoft signs accepted MSIX packages. Publishing the current EXE via the Store would still require publisher signing.

## First-time setup for maintainers

1. Review the [eligibility and security requirements](https://signpath.org/terms), enable MFA for the project team and [apply to the Foundation](https://signpath.org/apply). Provide the repository, release and privacy links. Approval depends on the Foundation's review.
2. After approval, connect only this repository to the [SignPath GitHub integration](https://docs.signpath.io/trusted-build-systems/github). Restrict the release policy to this repository, the Windows installer workflow and the main branch. Require manual approval for each request. Use [the installer configuration](installer/signpath.xml) as the default artifact configuration. It checks the ZIP member name, product and build version.
3. In GitHub, create an environment named `signing`. Restrict it to `main`. Add the submitter token as the environment secret `SIGNPATH_API_TOKEN`. Use a submitter account without approval rights. Keep credentials out of commits, issues and build logs.
4. Set the environment variables below in GitHub, using the values assigned to the project.

| Variable | Value |
| --- | --- |
| `SIGNPATH_ORGANIZATION_ID` | SignPath organization ID |
| `SIGNPATH_PROJECT_SLUG` | Project slug |
| `SIGNPATH_POLICY_SLUG` | Signing policy slug |
| `SIGNPATH_PUBLISHER` | Exact simple name on the approved signing certificate |

## Release procedure

1. Under **Actions → Windows installer → Run workflow**, select `main`. Leave signing off for a test build. This mode needs no signing credentials.
2. For an approved release, enable the signing request. Review the commit, test results and build origin in SignPath before approving. The job waits up to one hour.
3. Download **signed-installer**. The workflow checks the product, version, embedded Authenticode signature, publisher and timestamp before computing `SHA256SUMS.txt`. A failed check blocks this artifact.
4. Test the installer on a clean Windows profile. Publish the verified EXE and its matching checksum together in a new GitHub release. Link this policy and the privacy information from the release. Once the service is approved and used, include the Foundation's required credit on the project and release pages.

## Privacy

- **Desktop selections and pasted text** use local voices only. The player reads the selection or clipboard on request, keeps the text in memory and creates temporary audio files.
- **Claude Code** is optional. Its Stop hook can read the local transcript and saves answers as plain text. If local speech fails, the player sends the failed clip and remaining text to [Microsoft](https://www.microsoft.com/privacy/privacystatement) for speech synthesis. This also applies to prefetch and autoplay. Leave the Claude Code integration unchecked on a new installation to avoid this behavior.
- **Browser selections** pass the page title and selected text to the local player. Microsoft fallback is off by default and requires separate consent in the extension.
- **Setup** downloads [third-party components](installer/components.txt) from [GitHub](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement), [Hugging Face](https://huggingface.co/privacy), [PyPI](https://policies.python.org/pypi.org/Privacy-Notice/) and, if required, [Microsoft](https://www.microsoft.com/privacy/privacystatement). These links describe how each service handles download requests.

See the [player guide](GUIDE.md#privacy-and-voices) for storage locations and settings. The signing workflow can send the installer and its build provenance to [SignPath](https://signpath.io/privacy-policy). It runs on GitHub-hosted machines without access to users' local text or audio.
