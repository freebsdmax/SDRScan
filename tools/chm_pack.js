// SPDX-License-Identifier: GPL-3.0-or-later
// Packs a directory into a CHM file with chmkit (supports languageId,
// which the stock chmkit CLI does not expose).
// Usage: node chm_pack.js <inputDir> <output.chm> <title> <defaultTopic> <languageId>
const path = require("path");
const { CHMKit } = require(path.join(__dirname, "chmkit", "node_modules", "chmkit"));

async function main() {
  const [inputDir, outputPath, title, defaultTopic, languageArg] = process.argv.slice(2);
  const languageId = parseInt(languageArg || "1033", 10);
  const result = await CHMKit.pack(inputDir, outputPath, {
    title,
    defaultTopic,
    languageId,
    compression: true,
    verbose: false,
  });
  if (!result.success) {
    console.error(result.message);
    process.exit(1);
  }
  console.log(result.message);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
